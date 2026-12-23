from datetime import datetime, timedelta, timezone
from urllib.parse import parse_qs, unquote, urlparse
from django.conf import settings
from django.core.files.storage import FileSystemStorage
from storages.backends.s3boto3 import S3Boto3Storage


def is_s3_url_expired(url: str, buffer_seconds: int = 3600) -> bool:
    """
    Returns True if an S3 presigned URL is expired or within buffer_seconds of expiration.
    Returns False if url is not a presigned URL or is still valid.
    """
    if not url or "X-Amz-Date=" not in url or "X-Amz-Expires=" not in url:
        return False
    try:
        parsed = urlparse(url)
        params = parse_qs(parsed.query)
        amz_date_str = params.get("X-Amz-Date", [None])[0]
        amz_expires_str = params.get("X-Amz-Expires", [None])[0]
        if not amz_date_str or not amz_expires_str:
            return False
        signed_at = datetime.strptime(amz_date_str, "%Y%m%dT%H%M%SZ").replace(tzinfo=timezone.utc)
        expires_seconds = int(amz_expires_str)
        expiration_time = signed_at + timedelta(seconds=expires_seconds)
        now = datetime.now(timezone.utc)
        return now >= (expiration_time - timedelta(seconds=buffer_seconds))
    except Exception:
        return False


def is_s3_url_stale_for_field(url: str, field_file) -> bool:
    """
    Return True when stored URL is expired, local/unsigned, or does not reference field_file.name.
    """
    if not url:
        return True
    if is_s3_url_expired(url):
        return True
    try:
        parsed = urlparse(url)
        if not parsed.scheme or ("/media/" in parsed.path and not parsed.netloc):
            return True
        if "neon.tech" in parsed.netloc and "X-Amz-" not in parsed.query:
            return True
        if field_file:
            name = (getattr(field_file, "name", "") or "").lstrip("/")
            if name and parsed.scheme and name not in unquote(parsed.path):
                return True
    except Exception:
        pass
    return False


def resolve_stored_file_url(instance, file_field_name: str, url_field_name: str) -> str:
    """
    Return an accessible URL for a FileField/ImageField paired with a persisted URL column,
    self-healing expired or mismatched S3 links in the database.
    """
    field_file = getattr(instance, file_field_name, None)
    stored_url = getattr(instance, url_field_name, "") or ""
    model_cls = type(instance)

    if stored_url:
        if field_file and is_s3_url_stale_for_field(stored_url, field_file):
            try:
                fresh_url = field_file.url
                if fresh_url and fresh_url.startswith(("http://", "https://")) and fresh_url != stored_url:
                    setattr(instance, url_field_name, fresh_url)
                    if instance.pk:
                        model_cls.objects.filter(pk=instance.pk).update(**{url_field_name: fresh_url})
                    return fresh_url
            except Exception:
                pass
        return stored_url

    if field_file:
        try:
            url = field_file.url
            if url:
                if url.startswith(("http://", "https://")) and instance.pk:
                    setattr(instance, url_field_name, url)
                    model_cls.objects.filter(pk=instance.pk).update(**{url_field_name: url})
                return url
        except Exception:
            pass
    return ""


def prepare_cleared_url_fields(instance, field_pairs, kwargs) -> None:
    """Clear stored DB URL columns before save when an existing file field was cleared."""
    if not instance.pk:
        return
    update_fields = kwargs.get("update_fields")
    updated = set(update_fields) if update_fields is not None else None
    for file_field_name, url_field_name in field_pairs:
        if updated is not None and file_field_name not in updated and url_field_name not in updated:
            continue
        field_file = getattr(instance, file_field_name, None)
        stored_url = getattr(instance, url_field_name, "") or ""
        if not field_file and stored_url:
            setattr(instance, url_field_name, "")
            if updated is not None:
                updated.add(url_field_name)
    if updated is not None:
        kwargs["update_fields"] = list(updated)


def sync_saved_file_urls(instance, field_pairs, update_fields=None) -> None:
    """
    Persist S3/HTTP file URLs after super().save() so upload_to has finalized field_file.name.
    """
    if not instance.pk:
        return
    model_cls = type(instance)
    to_update = {}
    for file_field_name, url_field_name in field_pairs:
        field_file = getattr(instance, file_field_name, None)
        if not field_file:
            continue
        stored_url = getattr(instance, url_field_name, "") or ""
        if update_fields is not None and file_field_name not in update_fields and url_field_name not in update_fields:
            if not is_s3_url_stale_for_field(stored_url, field_file):
                continue
        try:
            url = field_file.url
            if url and url.startswith(("http://", "https://")) and url != stored_url:
                setattr(instance, url_field_name, url)
                to_update[url_field_name] = url
        except Exception:
            pass
    if to_update:
        model_cls.objects.filter(pk=instance.pk).update(**to_update)


class PublicMediaS3Storage(S3Boto3Storage):
    """Stores public uploaded media (e.g. course thumbnails, avatars) on S3 object storage."""
    file_overwrite = False
    default_acl = None
    querystring_auth = True
    querystring_expire = 604800  # 7 days (maximum allowed by AWS SigV4)

    def __init__(self, **settings_dict):
        settings_dict.setdefault("bucket_name", getattr(settings, "AWS_STORAGE_BUCKET_NAME", "uploads"))
        settings_dict.setdefault("endpoint_url", getattr(settings, "AWS_S3_ENDPOINT_URL", None))
        settings_dict.setdefault("region_name", getattr(settings, "AWS_S3_REGION_NAME", "ap-southeast-1"))
        settings_dict.setdefault("signature_version", getattr(settings, "AWS_S3_SIGNATURE_VERSION", "s3v4"))
        settings_dict.setdefault("location", "media")
        super().__init__(**settings_dict)


class PrivateS3Storage(S3Boto3Storage):
    """Stores protected private media (note PDFs, lesson videos) on S3 object storage."""
    file_overwrite = False
    default_acl = None
    querystring_auth = True
    querystring_expire = 604800  # 7 days (maximum allowed by AWS SigV4)

    def __init__(self, **settings_dict):
        settings_dict.setdefault("bucket_name", getattr(settings, "AWS_STORAGE_BUCKET_NAME", "uploads"))
        settings_dict.setdefault("endpoint_url", getattr(settings, "AWS_S3_ENDPOINT_URL", None))
        settings_dict.setdefault("region_name", getattr(settings, "AWS_S3_REGION_NAME", "ap-southeast-1"))
        settings_dict.setdefault("signature_version", getattr(settings, "AWS_S3_SIGNATURE_VERSION", "s3v4"))
        settings_dict.setdefault("location", "private_media")
        super().__init__(**settings_dict)


class PrivateFileSystemStorage(FileSystemStorage):
    """
    Maintains backward compatibility with existing migrations referencing PrivateFileSystemStorage.
    When USE_S3 is True, delegates file persistence to S3-compatible object storage.
    Otherwise persists to local PRIVATE_MEDIA_ROOT.
    """
    def __init__(self, location=None, base_url=None):
        self._s3_storage_instance = None
        if location is None:
            location = getattr(settings, "PRIVATE_MEDIA_ROOT", None)
        super().__init__(location=location, base_url=base_url)

    @property
    def use_s3(self):
        return getattr(settings, "USE_S3", False)

    @property
    def s3_storage(self):
        if self._s3_storage_instance is None:
            self._s3_storage_instance = PrivateS3Storage()
        return self._s3_storage_instance

    def _save(self, name, content):
        if self.use_s3:
            return self.s3_storage._save(name, content)
        return super()._save(name, content)

    def _open(self, name, mode="rb"):
        if self.use_s3:
            return self.s3_storage._open(name, mode=mode)
        return super()._open(name, mode=mode)

    def delete(self, name):
        if self.use_s3:
            return self.s3_storage.delete(name)
        return super().delete(name)

    def exists(self, name):
        if self.use_s3:
            return self.s3_storage.exists(name)
        return super().exists(name)

    def size(self, name):
        if self.use_s3:
            return self.s3_storage.size(name)
        return super().size(name)

    def url(self, name):
        if self.use_s3:
            return self.s3_storage.url(name)
        return super().url(name)

    def path(self, name):
        if self.use_s3:
            # S3 storage has no local path; raise NotImplementedError as standard
            raise NotImplementedError("This file is stored in S3 object storage and cannot be accessed via a local filesystem path.")
        return super().path(name)

    def get_valid_name(self, name):
        if self.use_s3:
            return self.s3_storage.get_valid_name(name)
        return super().get_valid_name(name)

    def get_available_name(self, name, max_length=None):
        if self.use_s3:
            return self.s3_storage.get_available_name(name, max_length=max_length)
        return super().get_available_name(name, max_length=max_length)

    def deconstruct(self):
        return ("core.storage.PrivateFileSystemStorage", [], {})


private_storage = PrivateFileSystemStorage()
