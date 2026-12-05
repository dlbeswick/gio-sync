from .gio import DEFAULT_FILE_ATTRIBUTES_STR, FileInfoProvider, GioSyncNotFound

from gi.repository import Gio # type: ignore
from gi.repository import GLib # type: ignore

import json
import logging
import os
import tempfile

from collections import OrderedDict
from dataclasses import dataclass
from enum import StrEnum
from typing import IO, Optional

_VERSION = 0


@dataclass
class SyncMetadata:
  src_path: str
  dst_path: str
  version: int = _VERSION

  @classmethod
  def from_json(cls, j):
    return SyncMetadata(j["src_path"], j["dst_path"], j["version"])

  def to_json(self):
    return { "src_path": self.src_path, "dst_path": self.dst_path, "version": self.version }

  
class SyncRecordOp(StrEnum):
  CREATE_OR_UPDATE = "cu"
  DELETE = "d"

    
@dataclass
class SyncRecord:
  ctime: int
  ftype: str
  inode: int
  mtime: int
  
  operation: SyncRecordOp
  """Operation that was applied to file."""
  
  size: int
  
  src_path: str
  """The 'path' portion of the source file's URI."""

  @classmethod
  def from_json(cls, j: dict):
    return cls(
      int(j["ctime"]),
      j["ftype"],
      int(j["inode"]),
      int(j["mtime"]),
      j["operation"],
      int(j["size"]),
      j["src_path"]
      )

  @classmethod
  def from_fileinfo(cls, op: SyncRecordOp, parent: Gio.File, info: Gio.FileInfo):
    return cls(
      info.get_attribute_uint64(Gio.FILE_ATTRIBUTE_TIME_CHANGED),
      'd' if info.get_file_type() == Gio.FileType.DIRECTORY else 'f',
      info.get_attribute_uint64(Gio.FILE_ATTRIBUTE_UNIX_INODE),
      info.get_modification_date_time().to_unix(),
      op,
      0 if info.get_file_type() == Gio.FileType.DIRECTORY else info.get_size(),
      parent.get_path() + "/" + info.get_name()
      )
  
  def to_json(self):
    return {
      "ctime": str(self.ctime),
      "ftype": self.ftype,
      "inode": str(self.inode),
      "mtime": str(self.mtime),
      "operation": self.operation,
      "size": str(self.size),
      "src_path": self.src_path
      }

  def get_basename(self):
    return self.src_path.split('/')[-1]

  
class SyncJournal:
  io: IO

  def __init__(self, io: IO):
    self.io = io
    self.io.seek(0)

  @classmethod
  def load_or_create(cls, path: str, metadata: SyncMetadata):
    journal = cls(open(path, "a+"))
    
    try:
      file_metadata = SyncMetadata.from_json(json.loads(journal.io.readline()))
      if file_metadata != metadata:
        raise RuntimeError("The sync database seems to have been used to sync from different destinations. " +
                           f"`{metadata.src_path} -> {metadata.dst_path}' " +
                           f"vs. sync db entry `{file_metadata.src_path} -> {file_metadata.dst_path}'" +
                           "Please review.")
    except (json.decoder.JSONDecodeError, KeyError):
      logging.info("Couldn't get journal metadata or db doesn't exist. Creating new journal.")
      journal.close()
      journal = cls(open(path, "w+"))
      journal.add_record(metadata)

    return journal
  
  def add_record(self, record: SyncMetadata | SyncRecord):
    json.dump(record.to_json(), self.io)
    self.io.write("\n")
    os.fsync(self.io.fileno())

  def close(self):
    self.io.close()

  def reset(self):
    self.io.seek(0)

    
@dataclass
class DbSyncRecord:
  record: SyncRecord
  visited: bool = False

  
class SyncDb:
  sync: SyncMetadata
  records: OrderedDict[str, DbSyncRecord] = OrderedDict()

  @classmethod
  def from_journal(cls, journal: SyncJournal):
    result = cls()

    journal.reset()
    
    result.sync = SyncMetadata.from_json(json.loads(journal.io.readline()))
    
    for l in journal.io:
      if not l:
        continue
      
      r = DbSyncRecord(record=SyncRecord.from_json(json.loads(l)), visited=False)

      if r.record.operation == SyncRecordOp.CREATE_OR_UPDATE:
        result.records[r.record.src_path] = r
      else:
        result.records.pop(r.record.src_path)
    
    return result

  def get_children(self, path: str):
    assert path[-1] != '/'
    assert self.get_entry_if(path)
    path_len = len(path)
    return [r for r in self.records.values()
            if r.record.src_path.startswith(path + '/')
            and '/' not in r.record.src_path[path_len+1:]]

  def get_entry_if(self, path: str) -> DbSyncRecord | None:
    assert len(path) == 0 or path[-1] != '/', path
    return self.records.get(path)

  def delete_record(self, path):
    del self.records[path]
    
  def update_record(self, record: DbSyncRecord):
    self.records[record.record.src_path] = record
  
  def write(self, path):
    with tempfile.NamedTemporaryFile('w', delete=False) as tmp:
      json.dump(self.sync.to_json(), tmp)
      tmp.write("\n")
      for record in self.records.values():
        json.dump(record.record.to_json(), tmp)
        tmp.write("\n")

      tmp.close()
      os.rename(tmp.name, path)
  

class FileInfoProviderSyncDb(FileInfoProvider):

  db: SyncDb
  name: str
  root: Gio.File
  _file: Optional[Gio.File] = None
  _record: Optional[SyncRecord] = None

  def __init__(self, db: SyncDb, root: Gio.File, name: str):
    assert len(name) == 0 or '/' not in name, name
    
    self.db = db
    self.name = name
    self.root = root

  @property
  def file(self) -> Gio.File:
    if not self._file:
      self._file = Gio.File.new_for_uri(self.get_uri())
    return self._file

  @property
  def record(self) -> SyncRecord | None:
    if not self._record:
      print("LOOKING FOR")
      print(self.get_path())
      print(self.db.records)
      result = self.db.get_entry_if(self.get_path())
      if result:
        self._record = result.record
      print("OK") if self._record else None
      
    return self._record
  
  def enumerate_children(self, attrs: list[str], flags: Gio.FileQueryInfoFlags) -> list[FileInfoProvider]:
    print(f"XXX {self.get_path()}")
    print(self.db.get_children(self.get_path()))
    result: list[FileInfoProvider] = [FileInfoProviderSyncDb(self.db, self.root,
                                                             r.record.src_path.lstrip(self.get_path()+'/'))
                                      for r in self.db.get_children(self.get_path())]

    print(f"children of {self.get_path()}")
    for e in result:
      print(e.get_path())
    return result
    
  def get_file_type(self) -> Gio.FileType:
    if not self.record:
      print("RAISING")
      print(self.get_path())
      raise GioSyncNotFound("No SyncDb entry", self.get_path())
      
    if self.record.ftype == 'd':
      return Gio.FileType.DIRECTORY
    elif self.record.ftype == 'l':
      return Gio.FileType.SYMBOLIC_LINK
    elif self.record.ftype == 'f':
      return Gio.FileType.REGULAR
    else:
      raise RuntimeError(f"Unknown file type {self.record.ftype} for {self.get_path()}")
    
  def get_modification_date_time(self) -> GLib.DateTime:
    if not self.record:
      raise RuntimeError(f"No SyncDb entry for {self.get_path()}")
    
    return GLib.DateTime.from_unix_utc(self.record.mtime)
    
  def get_name(self) -> str:
    return self.name

  def get_path(self) -> str:
    return (self.root.get_path().rstrip("/") + "/" + self.name).rstrip("/")
    
  def get_size(self) -> int:
    if not self.record:
      raise RuntimeError(f"No SyncDb entry for {self.name}")
    
    return self.record.size

  def get_uri(self) -> str:
    return (self.root.get_uri().rstrip('/') + '/' + self.name).rstrip("/")
  
  def has_attribute(self, attr: str) -> bool:
    return self._get_info().has_attribute(attr)
  
  def _get_info(self) -> Gio.File:
    if not self._info:
      self._info = self.file.query_info(DEFAULT_FILE_ATTRIBUTES_STR, Gio.FileQueryInfoFlags.NOFOLLOW_SYMLINKS)
    return self._info
