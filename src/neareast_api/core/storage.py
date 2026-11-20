from pathlib import Path


class MediaStorage:
    def __init__(self, settings):
        self.settings = settings
        self.client = None
        if settings.mediaBackend == "s3":
            import boto3

            if not settings.s3Bucket:
                raise ValueError("NEAREAST_S3_BUCKET is required for S3 storage")
            # IAM task roles supply credentials; application settings never contain access keys.
            self.client = boto3.client("s3", region_name=settings.awsRegion)
        elif settings.mediaBackend != "local":
            raise ValueError("NEAREAST_MEDIA_BACKEND must be local or s3")

    def localPath(self, storageKey):
        if Path(storageKey).name != storageKey:
            raise ValueError("Invalid storage key")
        return self.settings.mediaRoot / storageKey

    def putImage(self, storageKey, imageBytes):
        if self.client is not None:
            self.client.put_object(
                Bucket=self.settings.s3Bucket,
                Key=self.settings.s3Prefix + storageKey,
                Body=imageBytes,
                ContentType="image/jpeg",
                ServerSideEncryption="AES256",
            )
        else:
            destination = self.localPath(storageKey)
            destination.parent.mkdir(parents=True, exist_ok=True)
            destination.write_bytes(imageBytes)

    def deleteImage(self, storageKey):
        if self.client is not None:
            self.client.delete_object(
                Bucket=self.settings.s3Bucket,
                Key=self.settings.s3Prefix + storageKey,
            )
        else:
            self.localPath(storageKey).unlink(missing_ok=True)

    def signedUrl(self, storageKey):
        return self.client.generate_presigned_url(
            "get_object",
            Params={
                "Bucket": self.settings.s3Bucket,
                "Key": self.settings.s3Prefix + storageKey,
            },
            ExpiresIn=60,
        )
