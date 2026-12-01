from .gio import decode_uri, file_at, files_and_dirs_get, DEFAULT_FILE_ATTRIBUTES, FileEntry, GioSyncNotFound
from .gio_sync import SyncOperation
from gi.repository import Gio # type: ignore
from .matcher import Matcher, MatcherGitignore
from .matcher_finder import MatcherFinder, MatcherFinderGitignore

import json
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
  
  def append(self):
    # Append to IO
    # Sync
    pass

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


def sync_with_db(operation: SyncOperation, journal: SyncJournal):
  
  stack: deque[tuple[Gio.File, Gio.File, list[Matcher], list[Matcher]]] \
    = deque([(operation.src, operation.dst, operation.exclude_src, operation.exclude_dst)])

  db = SyncDb.from_journal(journal)
  
  done = 0
  progress_last = time.time()

  attrs = DEFAULT_FILE_ATTRIBUTES.union({
    Gio.FILE_ATTRIBUTE_TIME_MODIFIED,
    Gio.FILE_ATTRIBUTE_TIME_CHANGED,
    Gio.FILE_ATTRIBUTE_UNIX_INODE
  })
  
  while stack:
    src, dst, exclude_src, exclude_dst = stack.pop()

    # Note that the original destination path needs to be excluded from syncing operations, to avoid infinite
    # recursion in case the dest directory is nested in the source.
    src_files, src_dirs = files_and_dirs_get(src, [operation.dst], attrs, operation.case_insensitive_protect)
    
    # 1. Foreach file in src
    #    File in db?
    #      T. Db entry changed? Copy to dst.
    #      F. Check hashes, copy to dst if absent or different.
    #    Add to journal.
    #    Add to db + mark present.
    # 2. Reverse-foreach file in db
    #    Assert: db is ordered by path depth.
    #    a. File marked present?
    #       T. Pass.
    #       F. Delete from dst if present there.
    # 3. Write compacted journal.
