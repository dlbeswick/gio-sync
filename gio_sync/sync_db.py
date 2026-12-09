"""
gio-sync: Make use of the Gnome Gio library and GVFS to sync file paths.
Copyright (C) 2026 David Beswick

This program is free software: you can redistribute it and/or modify
it under the terms of the GNU Affero General Public License as published
by the Free Software Foundation, either version 3 of the License, or
(at your option) any later version.

This program is distributed in the hope that it will be useful,
but WITHOUT ANY WARRANTY; without even the implied warranty of
MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
GNU Affero General Public License for more details.

You should have received a copy of the GNU Affero General Public License
along with this program.  If not, see <https://www.gnu.org/licenses/>.

"""
from .gio import FileInfoProviderGio, checksum, decode_uri, DEFAULT_FILE_ATTRIBUTES_STR, FileInfoProvider, GioSyncNotFound

from gi.repository import Gio # type: ignore
from gi.repository import GLib # type: ignore

import json
import os
import tempfile
import time
import urllib.parse

from collections.abc import Iterable
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path
from typing import IO

_VERSION = 0


@dataclass
class SyncMetadata:
  src_path: str
  dst_path: str
  version: int = _VERSION
  is_complete: bool = False

  @classmethod
  def from_json(cls, j):
    return SyncMetadata(j["src_path"], j["dst_path"], j["version"], j.get("is_complete", False))

  @classmethod
  def matches_json(cls, j):
    return "is_complete" in j
  
  def to_json(self):
    return { "src_path": self.src_path, "dst_path": self.dst_path, "version": self.version,
             "is_complete": self.is_complete }

  def __eq__(self, rhs):
    return self.src_path == rhs.src_path and self.dst_path == rhs.dst_path

  
class SyncRecordOp(StrEnum):
  CREATE_OR_UPDATE = "cu"
  DELETE = "d"
  REFRESH_METADATA = "r"

    
@dataclass(frozen=True)
class SyncRecord:
  csum: int|None
  ctime: int
  ftype: str
  inode: int
  mtime: int
  
  operation: SyncRecordOp
  """Operation that was applied to file."""
  
  size: int
  
  path: str
  """The 'path' portion of the source file's URI with the prefix of the sync root removed."""

  @classmethod
  def from_json(cls, j: dict):
    return cls(
      j.get("csum"),
      int(j["ctime"]),
      j["ftype"],
      int(j["inode"]),
      int(j["mtime"]),
      j["operation"],
      int(j["size"]),
      j["path"]
      )

  def to_json(self):
    assert (self.csum or 0) <= 2**32
    
    return {
      "csum": self.csum,
      "ctime": str(self.ctime),
      "ftype": self.ftype,
      "inode": str(self.inode),
      "mtime": str(self.mtime),
      "operation": self.operation,
      "size": str(self.size),
      "path": self.path
      }

  @classmethod
  def from_file(cls, sync_root: Gio.File, op: SyncRecordOp, file: Gio.File, csum: int|None):
    """:param file: The source file that's one of the objects of the operation being recorded"""
    
    assert sync_root.get_path()[-1] != '/'
    info = file.query_info(DEFAULT_FILE_ATTRIBUTES_STR, Gio.FileQueryInfoFlags.NOFOLLOW_SYMLINKS)
      
    return cls(
      csum,
      info.get_attribute_uint64(Gio.FILE_ATTRIBUTE_TIME_CHANGED),
      'd' if info.get_file_type() == Gio.FileType.DIRECTORY else 'f',
      info.get_attribute_uint64(Gio.FILE_ATTRIBUTE_UNIX_INODE),
      info.get_modification_date_time().to_unix(),
      op,
      0 if info.get_file_type() == Gio.FileType.DIRECTORY else info.get_size(),
      (file.get_path()).removeprefix(sync_root.get_path()).lstrip('/')
      )
  
  def get_basename(self):
    return self.path.split('/')[-1] if self.has_parent() else ''

  def has_parent(self):
    return len(self.path) != 0
  
  def get_parent(self):
    """:return: empty string if the parent is root, or if the path itself is root."""
    return '/'.join(self.path.split('/')[:-1])

  def with_checksum(self, csum: int) -> 'SyncRecord':
    return SyncRecord(csum, self.ctime, self.ftype, self.inode, self.mtime, self.operation, self.size, self.path)

  
class SyncJournal:
  io: IO

  def __init__(self, io: IO):
    self.io = io
    self.io.seek(0)
    self.last_sync_time = time.time()

  def add_syncrecord(self, record: SyncRecord):
    self.add_record(record, record.operation != SyncRecordOp.REFRESH_METADATA)
  
  def add_record(self, record: SyncMetadata | SyncRecord, sync_hint: bool=True):
    json.dump(record.to_json(), self.io)
    self.io.write("\n")

    if sync_hint or time.time() - self.last_sync_time >= 10:
      self.io.flush()
      os.fsync(self.io.fileno())
      self.last_sync_time = time.time()

  def close(self):
    self.io.close()

  def reset(self):
    self.io.seek(0)

    
class SyncDb:
  sync: SyncMetadata|None = None
  records: dict[str, SyncRecord] = dict()
  parents: dict[str, dict[str, SyncRecord]] = dict()

  @classmethod
  def from_journal(cls, journal: SyncJournal, expected_metadata: SyncMetadata):
    result = cls()

    journal.reset()
    
    for l in journal.io:
      if not l:
        continue

      j = json.loads(l)
      
      if SyncMetadata.matches_json(j):
        result.sync = SyncMetadata.from_json(j)
        if result.sync != expected_metadata:
          raise RuntimeError("The sync database seems to have been used to sync from different destinations.\n\n"
                             f"Commandline is `{expected_metadata.src_path} -> {expected_metadata.dst_path}'\n"
                             f"vs. sync db entry `{result.sync.src_path} -> {result.sync.dst_path}'\n\n"
                             "Please review your commandline and sync db.")
      else:
        r = SyncRecord.from_json(j)

        match r.operation:
          case SyncRecordOp.CREATE_OR_UPDATE:
            result.update_record(r)
          case SyncRecordOp.REFRESH_METADATA:
            result.update_record(r)
          case SyncRecordOp.DELETE:
            result.delete_record(r)

    # This happens in the empty journal case.
    if result.sync is None:
      result.sync = expected_metadata
            
    # Important to add a new "incomplete" sync metadata record, otherwise incomplete runs may not be detected.
    assert not expected_metadata.is_complete
    journal.add_record(expected_metadata)

    return result

  def get_children(self, path: str) -> Iterable[SyncRecord]:
    assert path is not None
    assert len(path) == 0 or path[-1] != '/'
    # A missing entry in `self.parents' means that the path has no children.
    return self.parents.get(path, dict()).values()

  def get_entry_if(self, path: str) -> SyncRecord | None:
    assert path is not None
    assert len(path) == 0 or path[-1] != '/', path
    return self.records.get(path)

  def delete_record(self, record: SyncRecord):
    self.records.pop(record.path, None)
    self.parents.get(record.get_parent(), dict()).pop(record.path, None)
    
  def update_record(self, record: SyncRecord) -> bool:
    """:return: True if record was added, or updated and non identical."""

    if self.records.get(record.path) == record:
      return False
    
    self.delete_record(record)
    self.records[record.path] = record

    if record.has_parent():
      self.parents.setdefault(record.get_parent(), dict())[record.path] = record

    return True
  
  def write(self, path):
    assert self.sync
    self.sync.is_complete = True
    
    with tempfile.NamedTemporaryFile('w', dir=Path(path).parent, delete=False) as tmp:
      json.dump(self.sync.to_json(), tmp)
      tmp.write("\n")
      for record in sorted(self.records.values(), key=lambda x: x.path):
        json.dump(record.to_json(), tmp)
        tmp.write("\n")

      tmp.close()
      os.rename(tmp.name, path)
  

class FileInfoProviderSyncDb(FileInfoProvider):
  """This is a filesystem abstraction that uses a database to cache metadata. It's intended to speed up syncs on
  services like MTP that are very slow at walking directory trees and querying files, as long as the destination
  never changes by other means.

  If the database is "complete," then it's assumed that its entries match the state of the destination, which never
  changes outside of this process. In this case, a missing db entry is equivalent to a missing file on disk.

  If it's "incomplete," then only some metadata can be trusted. It can't be assumed that enumerating directories will
  give the correct result, but those entries that are there should represent existing files. If an entry isn't in the
  db, then there may still be an entry in the destination. For these cases, the class delegates to a "fallback"
  Gio file-based instance that can be used to query children and metadata.
  """

  db: SyncDb
  name: str
  parent: Gio.File
  root: Gio.File
  _file: Gio.File|None = None
  _record: SyncRecord|None = None
  fallback: FileInfoProviderGio|None = None

  def __init__(self, db: SyncDb, root: Gio.File, parent: Gio.File, name: str):
    assert len(name) == 0 or '/' not in name, name
    assert root.equal(parent) or root.get_relative_path(parent), (root.get_path(), parent.get_path())
    
    self.db = db
    self.name = name
    self.parent = parent
    self.root = root

    assert db.sync
    if not db.sync.is_complete:
      # In the case of a partially-built db, the metadata query operations will fall back to the real gio dest if no
      # entry is present in the db.
      # Otherwise, querying metadata for a provider that's missing from a completed db is an error.
      self.fallback = FileInfoProviderGio(self.file)

  @property
  def file(self) -> Gio.File:
    if not self._file:
      self._file = Gio.File.new_for_uri(self.get_uri())
    return self._file

  @property
  def record(self) -> SyncRecord | None:
    if not self._record:
      self._record = self.db.get_entry_if(self.get_root_relative_path())
      
    return self._record

  def enumerate_children(self, attrs: list[str], flags: Gio.FileQueryInfoFlags) -> list[FileInfoProvider]:
    result: list[FileInfoProvider]
    
    if self.fallback:
      # If the db is only partially built, then the directory enumerations aren't yet authorative.
      # Enumerate from the gio destination, then patch any existing db records back in to the result.
      # Any metadata from records that are present in a partially-built db journal are considered authorative.
      
      def get_db_provider_if_available(i: FileInfoProvider) -> FileInfoProvider:
        db_entry = self.db.get_entry_if(self.root.get_relative_path(i.file))
        if db_entry:
          return FileInfoProviderSyncDb(self.db, self.root, self.file, db_entry.get_basename())
        else:
          return i
        
      result = [get_db_provider_if_available(i) for i in self.fallback.enumerate_children(attrs, flags)]
      
    else:
      result = [FileInfoProviderSyncDb(self.db, self.root, self.file, r.get_basename())
                for r in self.db.get_children(self.get_root_relative_path())]
      
    return result
    
  def is_file_existence_definitive(self):
    return False
  
  def with_name(self, name: str) -> FileInfoProvider:
    return FileInfoProviderSyncDb(self.db, self.root, self.file, name)
  
  def get_basename(self) -> str:
    return self.name
  
  def get_checksum(self) -> int:
    if not self.record:
      if self.fallback:
        return self.fallback.get_checksum()
      else:
        raise GioSyncNotFound("No SyncDb entry", self.get_root_relative_path())

    if self.record.csum is None:
      self._record = self.record.with_checksum(checksum(self.file))

    assert self.record.csum
    return self.record.csum
  
  def get_checksum_if_calculated(self) -> int|None:
    return self.record.csum if self.record else None
  
  def get_file_type(self) -> Gio.FileType:
    if not self.record:
      if self.fallback:
        return self.fallback.get_file_type()
      else:
        raise GioSyncNotFound("No SyncDb entry", self.get_root_relative_path())
      
    if self.record.ftype == 'd':
      return Gio.FileType.DIRECTORY
    elif self.record.ftype == 'l':
      return Gio.FileType.SYMBOLIC_LINK
    elif self.record.ftype == 'f':
      return Gio.FileType.REGULAR
    else:
      raise RuntimeError(f"Unknown file type {self.record.ftype} for {self.get_path()}")

  def get_inode(self) -> int:
    if not self.record:
      if self.fallback:
        return self.fallback.get_inode()
      else:
        raise RuntimeError(f"No SyncDb entry for {self.get_root_relative_path()}")
    
    return self.record.inode
    
  def get_metadata_change_time(self) -> int|None:
    if not self.record:
      if self.fallback:
        return self.fallback.get_metadata_change_time()
      else:
        raise RuntimeError(f"No SyncDb entry for {self.get_root_relative_path()}")
    
    return self.record.ctime
    
  def get_modification_date_time(self) -> GLib.DateTime|None:
    if not self.record:
      if self.fallback:
        return self.fallback.get_modification_date_time()
      else:
        raise RuntimeError(f"No SyncDb entry for {self.get_root_relative_path()}")
    
    return GLib.DateTime.new_from_unix_utc(self.record.mtime)
    
  def get_name(self) -> str:
    return self.name

  def get_path(self) -> str:
    return (self.parent.get_path().rstrip("/") + "/" + self.name).rstrip("/")
    
  def get_root_relative_path(self) -> str:
    if self.root.equal(self.parent):
      result = self.name
    else:
      result = decode_uri(self.get_uri().removeprefix(self.root.get_uri()+'/'))

    assert result is not None, (self.get_uri(), self.root.get_uri())
    return result

  def get_size(self) -> int:
    if not self.record:
      if self.fallback:
        return self.fallback.get_size()
      else:
        raise RuntimeError(f"No SyncDb entry for {self.get_root_relative_path()}")
    
    return self.record.size

  def get_uri(self) -> str:
    return (self.parent.get_uri().rstrip('/') + '/' + urllib.parse.quote(self.name)).rstrip("/")
  
  def has_attribute(self, attr: str) -> bool:
    return True
