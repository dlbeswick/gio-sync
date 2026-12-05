import gi
gi.require_version("Gio", "2.0")
gi.require_version("GLib", "2.0")
from gi.repository import Gio # type: ignore
from gi.repository import GLib # type: ignore

from typing import Optional

import abc
import logging
import urllib.parse

DEFAULT_FILE_ATTRIBUTES = [Gio.FILE_ATTRIBUTE_STANDARD_NAME,
                           Gio.FILE_ATTRIBUTE_STANDARD_SIZE,
                           Gio.FILE_ATTRIBUTE_STANDARD_TYPE,
                           Gio.FILE_ATTRIBUTE_TIME_CHANGED,
                           Gio.FILE_ATTRIBUTE_TIME_MODIFIED,
                           Gio.FILE_ATTRIBUTE_UNIX_INODE]

DEFAULT_FILE_ATTRIBUTES_STR = ','.join(DEFAULT_FILE_ATTRIBUTES)

class GioSyncNotFound(RuntimeError):
  pass


class FileInfoProvider(abc.ABC):
  """Interface that allows reporting on file attributes such as sizes and mod times.

  Intended to allow use of the Diff class both with gio files and entries from a Sync DB."""

  @property
  def file(self) -> Gio.File:
    ...

  def enumerate_children(self, attrs: list[str], flags: Gio.FileQueryInfoFlags) -> list[FileInfoProvider]:
    ...

  def __eq__(self, rhs):
    if isinstance(rhs, FileInfoProvider):
      return self.file.equal(rhs.file)
    elif isinstance(rhs, Gio.File):
      return self.file.equal(rhs)
    else:
      raise RuntimeError("Bad comparison")
    
  def get_basename(self) -> str:
    ...
    
  def get_file_type(self) -> Optional[Gio.FileType]:
    ...
    
  def get_modification_date_time(self) -> Optional[GLib.DateTime]:
    ...
    
  def get_name(self) -> str:
    ...

  def get_path(self) -> str:
    ...
    
  def get_size(self) -> int:
    ...

  def get_uri(self) -> str:
    ...

  def has_attribute(self, attr: str) -> bool:
    ...

class FileInfoProviderGio(FileInfoProvider):

  _file: Gio.File
  _info: Optional[Gio.FileInfo]

  def __init__(self, file):
    self._file = file
    self._info = None
  
  @property
  def file(self) -> Gio.File:
    return self._file
    
  def enumerate_children(self, attrs: list[str], flags: Gio.FileQueryInfoFlags) -> list[FileInfoProvider]:
    enum = self.file.enumerate_children(','.join(attrs), flags)
    result: list[FileInfoProvider] = [FileInfoProviderGio(file_at(self.file, i.get_name())) for i in enum]
    enum.close()
    return result
    
  def get_basename(self) -> str:
    return self.file.get_basename()
    
  def get_file_type(self) -> Gio.FileType:
    try:
      return self._get_info().get_file_type()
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


def decode_uri(f: Gio.File):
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

def test_dir(path: Gio.File, attrs: list = DEFAULT_FILE_ATTRIBUTES) -> tuple[bool, FileInfoProvider]:
  """Return (is_dir, info) for the given path, where 'is_dir' is true if it's a directory.
  
  Raise GioSyncNotFound if the path is non-existent.
  """
  try:
    info = path.query_info(','.join(attrs), Gio.FileQueryInfoFlags.NONE)
  except GLib.GError as e:
    if e.matches(Gio.io_error_quark(), Gio.IOErrorEnum.NOT_FOUND):
      raise GioSyncNotFound("Path not found", path.get_uri())
    else:
      raise

  return info.get_file_type() == Gio.FileType.DIRECTORY, info
  
