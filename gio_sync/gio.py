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
import gi
gi.require_version("Gio", "2.0")
gi.require_version("GLib", "2.0")
from gi.repository import Gio # type: ignore
from gi.repository import GLib # type: ignore

import abc
import dataclasses
import logging
import sys
import time
import urllib.parse

from abc import abstractmethod
from hashlib import blake2b
from typing import Callable, Optional


DEFAULT_FILE_ATTRIBUTES = [Gio.FILE_ATTRIBUTE_STANDARD_NAME,
                           Gio.FILE_ATTRIBUTE_STANDARD_SIZE,
                           Gio.FILE_ATTRIBUTE_STANDARD_TYPE,
                           Gio.FILE_ATTRIBUTE_TIME_CHANGED,
                           Gio.FILE_ATTRIBUTE_TIME_MODIFIED,
                           Gio.FILE_ATTRIBUTE_UNIX_INODE]

DEFAULT_FILE_ATTRIBUTES_STR = ','.join(DEFAULT_FILE_ATTRIBUTES)

ProgressCallback = Callable[[int, int], None]

@dataclasses.dataclass
class ProgressDisplay:
  message: str
  delay: float = 1.0
  time_previous: float = dataclasses.field(default_factory=lambda: time.time())
  time_start: float = dataclasses.field(default_factory=lambda: time.time())
  progress_shown: bool = False

  def __enter__(self):
    return self
  
  def __exit__(self, exc_type, exc_value, traceback):
    self.finish()
  
  def callback(self):
    """:return: a lambda that can be supplied to Gio functions."""
    return lambda a, b: self.update(a, b)
  
  def update(self, current_num_bytes: int, total_num_bytes: int):
    """Show the progress of a file operation."""
    tv = time.time()

    # Print a progress message each `delay' seconds.
    if tv - self.time_previous < self.delay:
      return

    self.progress_shown = True

    rate = current_num_bytes / max(tv - self.time_start, 1)

    # VT100 control characters.
    # https://vt100.net/docs/vt510-rm/chapter4.html
    #
    # \r = carriage return. Without linefeed, it moves the cursor to beginning of line.
    # \033 = ESC, control code sequence indicator.
    # [K = erase line (search Erase in Line in above docs.)
    sys.stderr.write("\r\033[K")
    sys.stderr.write(
      "%s %dM out of %dM (%.2fM/s)" % (
        self.message, current_num_bytes/1024/1024, total_num_bytes/1024/1024, rate/1024/1024
      )
    )
    sys.stderr.flush()

    self.time_previous = tv

  def finish(self):
    """Should be called when the operation the progress is tracking has completed."""
    
    # After `delay' seconds, the program will begin to show file copy progress information.
    # VT100 control codes are being used to repeatedly update the progress display on a single line.
    # If this line has been shown, then clear it.
    if self.progress_shown:
      sys.stderr.write("\r\033[K")
      sys.stderr.flush()

    
def truncate(s: str, i: int) -> str:
  if len(s) <= i:
    return s
  else:
    return s[:i]+"..."
  
def checksum(file: Gio.Sync) -> int:
  msg = f"Checksum `{truncate(decode_uri(file.get_parent().get_uri()),16)}{truncate(file.get_basename(),32)}'"
  
  with ProgressDisplay(message=msg) as progress:
    try:
      io = file.read(None)
    except GLib.GError as e:
      if e.matches(Gio.io_error_quark(), Gio.IOErrorEnum.NOT_FOUND):
        raise GioSyncNotFound("Path not found", decode_uri(file.get_uri()))
      else:
        raise

    checksum = blake2b(digest_size=4)
    bytes_read = 0
    info = file.query_info(Gio.FILE_ATTRIBUTE_STANDARD_SIZE, Gio.FileQueryInfoFlags.NOFOLLOW_SYMLINKS)
    bytes_total = info.get_size()
    while True:
      bb = io.read_bytes(4096)
      if bb.get_size() == 0:
        break
      bytes_read += bb.get_size()
      checksum.update(bb.get_data())
      progress.update(bytes_read, bytes_total)

    io.close()
  
  assert len(checksum.digest()) <= 4
  return int.from_bytes(checksum.digest())


class GioSyncNotFound(RuntimeError):
  pass


class FileInfoProvider(abc.ABC):
  """Interface that allows reporting on file attributes such as sizes and mod times.

  Intended to allow use of the Diff class both with gio files and entries from a Sync DB.

  Contract:
  * All details should be current as of the point of time where the first method is called that queries the
    file's information, and should not change after that point.
  * The file need not exist.
  * Exceptions are raised if methods are called that require file existence.
  """

  @property
  def file(self) -> Gio.File:
    ...

  @abstractmethod
  def enumerate_children(self, attrs: list[str], flags: Gio.FileQueryInfoFlags) -> list[FileInfoProvider]:
    ...

  def __eq__(self, rhs):
    if isinstance(rhs, FileInfoProvider):
      return self.file.equal(rhs.file)
    elif isinstance(rhs, Gio.File):
      return self.file.equal(rhs)
    else:
      raise RuntimeError("Bad comparison")

  @abstractmethod
  def with_name(self, name: str) -> FileInfoProvider:
    ...
    
  @abstractmethod
  def is_file_existence_definitive(self) -> bool:
    """If this is true, then the file definitely exists in the destination if this object says it does.

    Some providers, such as metadata caching ones, may not provide this guarantee, and some client operations such as
    deciding whether to overwrite or not on copy may need to know when the guarantee is available.
    """
    ...
  
  @abstractmethod
  def get_basename(self) -> str:
    ...

  @abstractmethod
  def get_checksum(self) -> int:
    ...

  @abstractmethod
  def get_checksum_if_calculated(self) -> int|None:
    ...
    
  @abstractmethod
  def get_file_type(self) -> Gio.FileType:
    ...
    
  @abstractmethod
  def get_inode(self) -> int:
    ...
    
  @abstractmethod
  def get_metadata_change_time(self) -> Optional[int]:
    ...
    
  @abstractmethod
  def get_modification_date_time(self) -> Optional[GLib.DateTime]:
    ...
    
  @abstractmethod
  def get_name(self) -> str:
    ...

  @abstractmethod
  def get_path(self) -> str:
    ...
    
  @abstractmethod
  def get_size(self) -> int:
    ...

  @abstractmethod
  def get_uri(self) -> str:
    ...

  @abstractmethod
  def has_attribute(self, attr: str) -> bool:
    """:param attr: A valid Gio file attribute string."""
    ...

  def get_uri_decoded(self) -> str:
    return decode_uri(self.get_uri())
    
    
class FileInfoProviderGio(FileInfoProvider):

  _csum: int|None = None
  _file: Gio.File
  _info: Optional[Gio.FileInfo]

  def __init__(self, file):
    self._file = file
    self._info = None
  
  @property
  def file(self) -> Gio.File:
    return self._file

  def is_file_existence_definitive(self):
    return True
  
  def with_name(self, name: str) -> FileInfoProvider:
    return FileInfoProviderGio(file_at(self._file, name))
    
  def enumerate_children(self, attrs: list[str], flags: Gio.FileQueryInfoFlags) -> list[FileInfoProvider]:
    enum = self.file.enumerate_children(','.join(attrs), flags)
    result: list[FileInfoProvider] = [FileInfoProviderGio(file_at(self.file, i.get_name())) for i in enum]
    enum.close()
    return result
    
  def get_basename(self) -> str:
    result = self.file.get_basename()
    assert result, self.file.get_uri()
    return result
    
  def get_checksum(self) -> int:
    if not self._csum:
      self._csum = checksum(self.file)

    return self._csum

  def get_checksum_if_calculated(self) -> int|None:
    return self._csum
  
  def get_file_type(self) -> Gio.FileType:
    try:
      return self._get_info().get_file_type()
    except GLib.GError as e:
      if e.matches(Gio.io_error_quark(), Gio.IOErrorEnum.NOT_FOUND):
        raise GioSyncNotFound("Path not found", self.file.get_uri())
      else:
        raise
    
  def get_inode(self) -> int:
    return self._get_info().get_attribute_uint64(Gio.FILE_ATTRIBUTE_UNIX_INODE)
    
  def get_metadata_change_time(self) -> Optional[int]:
    try:
      return self._get_info().get_attribute_uint64(Gio.FILE_ATTRIBUTE_TIME_CHANGED)
    except GLib.GError as e:
      if e.matches(Gio.io_error_quark(), Gio.IOErrorEnum.NOT_FOUND):
        raise GioSyncNotFound("Path not found", self.file.get_uri())
      else:
        raise
    
  def get_modification_date_time(self) -> GLib.DateTime:
    return self._get_info().get_modification_date_time()
    
  def get_name(self) -> str:
    return self._get_info().get_name()

  def get_path(self) -> str:
    return self.file.get_path()

  def get_size(self) -> int:
    return self._get_info().get_size()

  def get_uri(self) -> str:
    return self.file.get_uri()
  
  def has_attribute(self, attr: str) -> bool:
    return self._get_info().has_attribute(attr)
  
  def _get_info(self) -> Gio.File:
    if not self._info:
      self._info = self.file.query_info(DEFAULT_FILE_ATTRIBUTES_STR, Gio.FileQueryInfoFlags.NOFOLLOW_SYMLINKS)
    return self._info


def decode_uri(f: str):
  return urllib.parse.unquote(f)

def file_at(gfile: Gio.File, *paths: str) -> Gio.File:
  """Construct a new Gio.File having the base URI of 'gfile', and path segments given by 'paths'."""
  return Gio.File.new_for_uri(gfile.get_uri() + '/' + '/'.join([urllib.parse.quote(f) for f in paths]))


def files_and_dirs_get(file_info: FileInfoProvider, exclude: list[Gio.File], attrs_extra: set,
                       case_insensitive_protect: bool
                       ) -> tuple[list[FileInfoProvider], list[FileInfoProvider]]:
  """Get a list of metadata of directories and files at the given path.

  If a path to a file is given, rather than a path to a directory, then just that single file will be returned
  with an empty list of dirs.
   
  :params gfile: A path to a file or directory.
  :params exclude: A list of paths that should be excluded from the results. Checked with Gio.File.equal.
  :params case_insensitive_protect: Throws an error if two files having different cases are found.
  :return: A tuple of FileEntry objects with content [directories, files].
  """

  attrs = list(set(DEFAULT_FILE_ATTRIBUTES).union(attrs_extra))

  is_dir = file_info.get_file_type() == Gio.FileType.DIRECTORY

  if not is_dir:
    return ([file_info], [])
    
  files: list[FileInfoProvider] = []
  dirs: list[FileInfoProvider] = []

  for f in file_info.enumerate_children(list(attrs), Gio.FileQueryInfoFlags.NOFOLLOW_SYMLINKS):
    child_file = file_at(file_info, f.get_name())
    if any(ex == child_file for ex in exclude):
      logging.info("Skipping file: %s", decode_uri(child_file.get_uri()))
      continue

    if f.get_file_type() == Gio.FileType.DIRECTORY:
      dirs.append(f)
    elif f.get_file_type() == Gio.FileType.REGULAR:
      files.append(f)

  if case_insensitive_protect:
    fileset = {}
    
    for f in files:
      bn = f.get_basename()
      assert bn is not None, f.get_uri()
      
      lower = f.get_basename().lower()
      if lower in fileset:
        fileset[lower].append(f)
      else:
        fileset[lower] = [f]

    dupes = []
    
    for v in fileset.values():
      if len(v) > 1:
        dupes.extend(v)
        
    if dupes:
      raise RuntimeError(
        "Some filenames differ only by case. This will cause problems in the destination!\n\n" +
        "Problem files: \n\n" + '\n'.join(f.get_uri() for f in dupes)
      )
      
  return (files, dirs)

def progress_operation_show(num_dirs_remaining: int, num_files_done: int):
  """Print the known progress of the entire copy operation so far."""
  logging.info(f"Progress: {num_dirs_remaining} dirs remaining, synced {num_files_done} files")
