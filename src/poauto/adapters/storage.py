"""File storage behind one small interface, so that the cloud store can change."""
from pathlib import Path


class LocalStorage:
    def __init__(self, root: str):
        self.root = Path(root).resolve()

    def _path(self, key: str) -> Path:
        p = (self.root / key).resolve()
        if not p.is_relative_to(self.root):
            raise ValueError("path outside storage")
        return p

    def put(self, key: str, data: bytes):
        p = self._path(key)
        p.parent.mkdir(parents=True, exist_ok=True)
        tmp = p.with_name(p.name + ".tmp")
        tmp.write_bytes(data)
        tmp.replace(p)

    def get(self, key: str) -> bytes:
        return self._path(key).read_bytes()

    def delete_prefix(self, prefix: str):
        import shutil
        p = self._path(prefix)
        if p != self.root and p.is_dir():
            shutil.rmtree(p)


class BlobStorage:
    def __init__(self, account_url: str, container: str, credential):
        from azure.storage.blob import ContainerClient
        self.c = ContainerClient(account_url, container, credential=credential)

    def put(self, key: str, data: bytes):
        self.c.upload_blob(key, data, overwrite=True)

    def get(self, key: str) -> bytes:
        return self.c.download_blob(key).readall()

    def delete_prefix(self, prefix: str):
        if not prefix.strip("/"):
            raise ValueError("empty prefix")
        for b in self.c.list_blobs(name_starts_with=prefix.rstrip("/") + "/"):
            self.c.delete_blob(b.name)
