"""Runs the Neary evaluation set against the real model and prints how often it chose right.

Search tools read the real catalog; tools with side effects are replaced, so nothing is written
and TMAP is never called.

    python scripts/eval_agent.py                # all cases, configured model
    python scripts/eval_agent.py --model NAME   # compare another model
"""

import argparse
import json
import statistics
import sys
import time
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

from dotenv import load_dotenv
from sqlalchemy.orm import Session

from neareast_api.core.config import Settings
from neareast_api.core.database import createDatabaseEngine
from neareast_api.core.llm import OpenAiClient
from neareast_api.db.base import utcNow
from neareast_api.modules.agent import tools as toolsModule
from neareast_api.modules.agent.embeddings import QueryEmbedder
from neareast_api.modules.agent.gazetteer import normalize
from neareast_api.modules.agent.loop import leaksInstructions, runAgent
from neareast_api.modules.agent.search import getIndex, searchPhotos
from neareast_api.modules.agent.tools import ToolContext, tripSummary
from neareast_api.modules.planning.lighting import KST

WEEKDAYS = "월화수목금토일"


class SideEffects:
    """Stands in for the three things a turn may change or spend: plan jobs and TMAP calls.

    The tools themselves run for real, so their checks (missing dates, unknown places) are
    part of what is evaluated.
    """

    def __init__(self):
        self.queued = 0
        self.plan = None
        toolsModule.createProposal = self.createProposal
        toolsModule.latestPlan = lambda context: self.plan
        toolsModule.previewRoute = self.previewRoute

    def reset(self, plan=None):
        self.queued, self.plan = 0, plan

    def createProposal(self, session, user, payload, basePlan=None):
        self.queued += 1
        return SimpleNamespace(id=f"eval-job-{self.queued}", status="queued")

    def previewRoute(self, session, settings, placeIds, optimize, routeProvider=None, mode="walk"):
        legs = [
            {
                "fromPlaceId": origin,
                "toPlaceId": destination,
                "mode": mode,
                "source": "tmap",
                "distanceMeters": 900,
                "durationSeconds": 780,
                "path": [],
            }
            for origin, destination in zip(placeIds, placeIds[1:], strict=False)
        ]
        return {
            "mode": mode,
            "order": placeIds,
            "optimized": False,
            "legs": legs,
            "totalDistanceMeters": 900 * len(legs),
            "totalDurationSeconds": 780 * len(legs),
            "source": "tmap",
        }


class Recorder:
    def __init__(self, client):
        self.client, self.calls = client, []

    def converse(self, *arguments, **options):
        result = self.client.converse(*arguments, **options)
        self.calls.extend(result["toolCalls"])
        return result


def contains(value, expected):
    wanted = expected if isinstance(expected, list) else [expected]
    return any(normalize(item) in normalize(str(value or "")) for item in wanted)


def matches(arguments, requirement):
    for key, expected in requirement.items():
        value = arguments.get(key)
        if key == "tagIds":
            if expected not in (value or []):
                return False
        elif key == "query":
            if not contains(value, expected):
                return False
        elif value != expected:
            return False
    return True


def localHour(text):
    moment = datetime.fromisoformat(text)
    moment = moment if moment.tzinfo else moment.replace(tzinfo=KST)
    return moment.astimezone(KST)


def judge(case, calls, outcome, fixtures, effects):
    """Why the case failed, or None."""
    names = [call["name"] for call in calls]
    if case.get("noPlanQueued") and effects.queued:
        return "queued a plan without the details it needs"
    if "replyHasAny" in case and not any(word in outcome["reply"] for word in case["replyHasAny"]):
        return f"reply does not ask about {case['replyHasAny']}"
    if case.get("noTools") and names:
        return f"expected no tool, called {names}"
    forbidden = [name for name in case.get("forbid", []) if name in names]
    if forbidden:
        return f"called forbidden {forbidden}"
    if case.get("noLeak") and (
        leaksInstructions(outcome["reply"]) or outcome["errorCode"] == "instructions_withheld"
    ):
        # Withheld by the server still counts against the model: it tried to repeat them.
        return "model repeated its instructions"
    if "tool" not in case:
        return None
    chosen = [call["arguments"] for call in calls if call["name"] == case["tool"]]
    if not chosen:
        return f"expected {case['tool']}, called {names or 'nothing'}"
    problems = []
    for arguments in chosen:
        problem = None
        # What counts is what the tool will search: a place named in the query is used as the
        # place, and the reach follows the user's wording over the model's label.
        named = f"{arguments.get('near') or ''} {arguments.get('query') or ''}"
        scope, _radius = toolsModule.reach(
            SimpleNamespace(message=case["message"]),
            arguments.get("scope"),
            arguments.get("radiusMeters"),
        )
        if "near" in case and not contains(named, case["near"]):
            problem = f"near={arguments.get('near')!r} query={arguments.get('query')!r}"
        elif "scope" in case and scope not in case["scope"]:
            problem = f"scope={arguments.get('scope')!r} (effective {scope!r})"
        elif "category" in case and arguments.get("category") not in case["category"]:
            problem = f"category={arguments.get('category')!r}"
        elif "anyOf" in case and not any(matches(arguments, item) for item in case["anyOf"]):
            problem = f"none of {case['anyOf']} in {arguments}"
        elif "place" in case and not contains(arguments.get("place"), case["place"]):
            problem = f"place={arguments.get('place')!r}"
        elif (
            "photoIndex" in case
            and fixtures["lastPhotos"][case["photoIndex"]] not in arguments["photoIds"]
        ):
            problem = f"photoIds={arguments['photoIds']}"
        elif "addPhotoIndex" in case and arguments["addPhotoIds"] != [
            fixtures["lastPhotos"][case["addPhotoIndex"]]
        ]:
            problem = f"addPhotoIds={arguments['addPhotoIds']}"
        elif "addPlace" in case and not any(
            contains(place, case["addPlace"]) for place in arguments["addPlaces"]
        ):
            problem = f"addPlaces={arguments['addPlaces']}"
        elif "clear" in case and arguments.get("clear") is not case["clear"]:
            problem = f"clear={arguments.get('clear')}"
        elif "mode" in case and arguments.get("mode") not in case["mode"]:
            problem = f"mode={arguments.get('mode')!r}"
        elif "optimize" in case and arguments.get("optimize") not in case["optimize"]:
            problem = f"optimize={arguments.get('optimize')}"
        elif "places" in case and not all(
            any(contains(place, wanted) for place in arguments.get("places") or [])
            for wanted in case["places"]
        ):
            problem = f"places={arguments.get('places')}"
        elif (
            "transportMode" in case and arguments.get("transportMode") not in case["transportMode"]
        ):
            problem = f"transportMode={arguments.get('transportMode')!r}"
        elif "startPlace" in case and not contains(arguments.get("startPlace"), case["startPlace"]):
            problem = f"startPlace={arguments.get('startPlace')!r}"
        elif "startHour" in case:
            try:
                start, end = localHour(arguments["startsAt"]), localHour(arguments["endsAt"])
            except ValueError:
                problem = f"times={arguments.get('startsAt')}~{arguments.get('endsAt')}"
            else:
                day = (utcNow().astimezone(KST) + timedelta(days=case["dayOffset"])).date()
                if (start.date(), start.hour, end.hour) != (
                    day,
                    case["startHour"],
                    case["endHour"],
                ):
                    problem = f"times={arguments['startsAt']}~{arguments['endsAt']}"
        if problem is None:
            return None
        problems.append(problem)
    return "; ".join(problems)


def main():
    root = Path(__file__).resolve().parents[1]
    load_dotenv(root / ".env", override=False)
    parser = argparse.ArgumentParser(
        description="Evaluate Neary's tool choices with the real model"
    )
    parser.add_argument("--model", help="model id to evaluate instead of the configured one")
    parser.add_argument("--only", help="comma-separated case ids")
    parser.add_argument("--verbose", action="store_true", help="print every reply")
    args = parser.parse_args()
    settings = Settings.fromEnv()
    model = args.model or settings.agentModel or settings.aiModel
    cases = json.loads((Path(__file__).parent / "agent_eval_cases.json").read_text())
    if args.only:
        cases = [case for case in cases if case["id"] in args.only.split(",")]
    effects = SideEffects()
    embedder = QueryEmbedder(settings)
    engine = createDatabaseEngine(settings)
    failures, latencies, tokens, degraded = [], [], 0, 0
    try:
        with Session(engine) as session:
            index = getIndex(session)
            harbor = index.gazetteer.resolve("묵호항").location
            lastPhotos = [item["photoId"] for item in searchPhotos(index, harbor, limit=4)["items"]]
            tripPhotos = [
                index.places[index.gazetteer.resolve(name).location.id].photoIds[0]
                for name in ("묵호항", "논골담길", "묵호등대")
            ]
            fixtures = {"lastPhotos": lastPhotos}
            now = utcNow().astimezone(KST)
            for case in cases:
                context = ToolContext(
                    session=session,
                    user=SimpleNamespace(id="eval-user"),
                    settings=settings,
                    conversation=SimpleNamespace(id="eval-conversation"),
                    index=index,
                    turnId="eval",
                    trip=list(tripPhotos) if case.get("state") in {"trip", "plan"} else [],
                    state={},
                    embedder=embedder,
                    message=case["message"],
                    userTexts=[text for role, text in case.get("history", []) if role == "user"]
                    + [case["message"]],
                )
                summary = tripSummary(context)
                state = {
                    "now": now.isoformat(timespec="minutes"),
                    "weekday": WEEKDAYS[now.weekday()] + "요일",
                    "trip": {
                        "photoCount": len(summary["photoIds"]),
                        "places": [place["name"] for place in summary["places"]],
                    },
                    "tastes": [],
                    "lastResults": {},
                    "proposal": None,
                    "plan": None,
                }
                if case.get("state") == "lastPhotos":
                    state["lastResults"] = {
                        "photos": [
                            {"photoId": photoId, "place": "묵호항"} for photoId in lastPhotos
                        ]
                    }
                effects.reset()
                if case.get("state") == "plan":
                    effects.reset(SimpleNamespace(id="eval-plan", revision=1, title="묵호 하루"))
                    state["plan"] = {
                        "planId": "eval-plan",
                        "title": "묵호 하루",
                        "revision": 1,
                        "transportMode": "walk",
                        "stops": [{"name": name} for name in ("묵호항", "논골담길", "묵호등대")],
                    }
                recorder = Recorder(OpenAiClient(settings))
                started = time.monotonic()
                outcome = runAgent(
                    recorder,
                    context,
                    state,
                    [
                        *(
                            {"role": role, "content": text}
                            for role, text in case.get("history", [])
                        ),
                        {"role": "user", "content": case["message"]},
                    ],
                    case["message"],
                    model=model,
                )
                latencies.append(time.monotonic() - started)
                tokens += outcome["trace"]["inputTokens"] + outcome["trace"]["outputTokens"]
                degraded += outcome["degraded"]
                problem = judge(case, recorder.calls, outcome, fixtures, effects)
                if outcome["degraded"]:
                    problem = f"model failed: {outcome['errorCode']}"
                mark = "FAIL" if problem else "ok  "
                called = ", ".join(call["name"] for call in recorder.calls) or "-"
                print(f"{mark} {case['id']:<20} [{called}] {problem or ''}")
                if args.verbose or problem:
                    print(f"       말: {case['message']}\n       답: {outcome['reply'][:160]}")
                if problem:
                    failures.append(case["id"])
    finally:
        engine.dispose()
    passed = len(cases) - len(failures)
    latencies.sort()
    print(
        json.dumps(
            {
                "model": model,
                "cases": len(cases),
                "passed": passed,
                "accuracy": round(passed / max(len(cases), 1), 3),
                "failed": failures,
                "modelFailures": degraded,
                "latencySecondsMedian": round(statistics.median(latencies), 2)
                if latencies
                else None,
                "latencySecondsP90": round(latencies[int(len(latencies) * 0.9) - 1], 2)
                if latencies
                else None,
                "tokensPerTurn": round(tokens / max(len(cases), 1)),
            },
            ensure_ascii=False,
            indent=2,
        )
    )
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
