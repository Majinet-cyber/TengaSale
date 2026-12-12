"""Durable private media storage.

DatabaseMediaStorage writes uploads to core.StoredMedia (the application's own
Postgres), so a redeploy or restart can never wipe ID photos. Reads fall back to
MEDIA_ROOT for files written before the switch. Files never get a public URL:
`url()` points at /media/<name>, which config.media_views serves only to users
allowed to see that application's evidence.
"""
from __future__ import annotations

import mimetypes
import posixpath
from io import BytesIO

from django.conf import settings
from django.core.files.base import ContentFile, File
from django.core.files.storage import FileSystemStorage, Storage
from django.utils.deconstruct import deconstructible
from django.utils.encoding import filepath_to_uri


@deconstructible
class DatabaseMediaStorage(Storage):
    def __init__(self):
        self._disk = FileSystemStorage()

    def _model(self):
        from core.models import StoredMedia
        return StoredMedia

    def _open(self, name, mode="rb"):
        row = self._model().objects.filter(name=name).only("content").first()
        if row is not None:
            f = File(BytesIO(bytes(row.content)), name=name)
            f.mode = mode
            return f
        return self._disk.open(name, mode)

    def _save(self, name, content):
        if hasattr(content, "seek"):
            content.seek(0)
        data = content.read()
        if isinstance(data, str):
            data = data.encode()
        self._model().objects.create(
            name=name, content=data, size=len(data),
            content_type=mimetypes.guess_type(name)[0] or "application/octet-stream",
        )
        return name

    def exists(self, name):
        return self._model().objects.filter(name=name).exists() or self._disk.exists(name)

    def delete(self, name):
        self._model().objects.filter(name=name).delete()
        if self._disk.exists(name):
            self._disk.delete(name)

    def size(self, name):
        row = self._model().objects.filter(name=name).only("size").first()
        return row.size if row is not None else self._disk.size(name)

    def url(self, name):
        return posixpath.join(settings.MEDIA_URL, filepath_to_uri(name))

    def listdir(self, path):
        prefix = path.rstrip("/") + "/" if path else ""
        files, dirs = set(), set()
        for name in self._model().objects.filter(name__startswith=prefix).values_list("name", flat=True):
            rest = name[len(prefix):]
            (dirs if "/" in rest else files).add(rest.split("/")[0])
        return sorted(dirs), sorted(files)

    def path(self, name):
        raise NotImplementedError("Database media has no filesystem path.")

    def get_accessed_time(self, name):
        return self.get_created_time(name)

    def get_created_time(self, name):
        row = self._model().objects.filter(name=name).only("created_at").first()
        return row.created_at if row else self._disk.get_created_time(name)

    get_modified_time = get_created_time


def save_bytes(storage, name, data: bytes) -> str:
    return storage.save(name, ContentFile(data))
