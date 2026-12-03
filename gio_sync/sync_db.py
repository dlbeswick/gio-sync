from .diff import Diff
from .gio import (decode_uri, file_at, files_and_dirs_get, progress_operation_show, DEFAULT_FILE_ATTRIBUTES,
                  FileInfoProvider, GioSyncNotFound)
from .matcher import Matcher, MatcherGitignore
from .matcher_finder import MatcherFinder, MatcherFinderGitignore

from gi.repository import Gio # type: ignore
from gi.repository import GLib # type: ignore

import json
import logging
import os
import time

from collections import deque, OrderedDict
from dataclasses import dataclass
from typing import IO

_VERSION = 1

@dataclass
class SyncMetadata:
  src_path: str
  dst_path: str
  version: int

  @classmethod
  def from_json(cls, j):
    return SyncMetadata(j["src_path"], j["dst_path"], j["version"])

  def to_json(self, j):
    return { "src_path": self.src_path, "dst_path": self.dst_path }
  
class SyncRecord:
  ctime: int
  ftype: str
  inode: int
  mtime: int
  size: int
  src_path: str

  @classmethod
  def from_json(cls, j: dict):
    return cls(
      int(j["ctime"]),
      j["ftype"],
      int(j["inode"]),
      int(j["mtime"]),
      int(j["size"]),
      j["src_path"]
      )

  @classmethod
  def from_fileinfo(cls, info: Gio.FileInfo):
    return cls(
      info.get_attribute_int64(Gio.FILE_ATTRIBUTE_TIME_CREATED),
      'd' if info.get_file_type() == Gio.FileType.DIRECTORY else 'f',
      info.get_attribute_int64(Gio.FILE_ATTRIBUTE_UNIX_INODE),
      info.get_modification_date_time().to_unix(),
      info.get_size(),
      info.get_name()
      )
  
  def to_json(self, j: dict):
    return {
      "ctime": str(self.ctime),
      "ftype": str(self.ftype),
      "inode": str(self.inode),
      "mtime": str(self.mtime),
      "size": str(self.size),
      "src_path": str(self.src_path)
      }

class SyncJournal:
  io: IO

  def __init__(self, io):
    self.io = io
    self.io.seek(0)
  
  def add_record(self, record: SyncRecord):
    json.dump(record, self.io)
    self.io.write("\n")
    os.fsync(self.io.fileno())

  def close(self):
    self.io.close()

@dataclass
class DbSyncRecord:
  record: SyncRecord
  visited: bool
    
class SyncDb:
  sync: SyncMetadata
  records: OrderedDict[str, DbSyncRecord]

  @classmethod
  def from_journal(cls, journal: SyncJournal):
    result = cls()

    oldpos = journal.io.tell()
    journal.io.seek(0)
    
    result.sync = SyncMetadata.from_json(json.loads(journal.io.readline()))
    
    for l in journal.io:
      r = DbSyncRecord(record=SyncRecord.from_json(json.loads(l)), visited=False)
      result.records[r.record.src_path] = r
      
    journal.io.seek(oldpos)
    
    return result

  def has_entry(self, src_path: str):
    return src_path in self.records
