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
from .diff import Diff
from .gio import (DEFAULT_FILE_ATTRIBUTES, FileInfoProvider, GioSyncNotFound, decode_uri, file_at,
                  files_and_dirs_get, ProgressDisplay, progress_operation_show)
from .matcher import Matcher
from .matcher_finder import MatcherFinder
from .sync_db import SyncRecordOp

from gi.repository import Gio, GLib # type: ignore
from collections import deque
from dataclasses import dataclass
from typing import Callable

import itertools
import logging
import time

OnFileOperation = Callable[[Gio.File, SyncRecordOp, int|None], None]
"""Source or destination file, operation, optional checksum."""


@dataclass 
class SyncOperation:
  src: str
  dst: str
  compare_csum: bool
  compare_csum_on_copy: bool
  compare_ctimes: bool
  compare_inodes: bool
  dry_run: bool
  size_only: bool
  case_insensitive_protect: bool
  exclude_src: list[Matcher]
  exclude_dst: list[Matcher]
  exclude_matcher_finders: list[MatcherFinder]
    
  
def sync_recurse(src: FileInfoProvider, dst: FileInfoProvider, sync_op: SyncOperation,
                 on_operation: OnFileOperation = lambda _, __, ___: None) -> int:
  
  """Syncronize 'src' and 'dst' so that the files at 'dst' match the files at 'src' in content.

  Files and directories present in 'src' but missing from 'dst' will be copied.
  Files and directories missing from 'src' but present in 'dst' will be deleted from 'dst'.

  :params src: May be a directory or file.
  :params dst: Must be a directory.
  :return: The number of files, but not directories, checked during the operation.
  """

  stack: deque[tuple[FileInfoProvider, FileInfoProvider, list[Matcher], list[Matcher]]] \
    = deque([(src, dst, sync_op.exclude_src, sync_op.exclude_dst)])
  
  logging.debug(f"Final sync operation configuration: {sync_op}")
    
  done = 0
  progress_last = time.time()
  dst_original = dst

  attrs = set(DEFAULT_FILE_ATTRIBUTES)
  
  while stack:
    src, dst, exclude_src, exclude_dst = stack.pop()

    # Note that the original destination path needs to be excluded from syncing operations, to avoid infinite
    # recursion in case the dest directory is nested in the source.
    src_files, src_dirs = files_and_dirs_get(src, [dst_original], attrs, sync_op.case_insensitive_protect)

    try:
      dst_files, dst_dirs = files_and_dirs_get(dst, [], attrs, sync_op.case_insensitive_protect)
    except GioSyncNotFound as e:
      dst_files = []
      dst_dirs = []

      # Any destination directory not found will be created.
      try:
        if not sync_op.dry_run:
          dst.file.make_directory()
          logging.info(f"+/ {decode_uri(dst.file.get_uri())}")
          on_operation(src.file, SyncRecordOp.CREATE_OR_UPDATE, None)
      except GLib.GError as e:
        if not e.matches(Gio.io_error_quark(), Gio.IOErrorEnum.EXISTS):
          logging.error(f"Problem creating directory `{decode_uri(dst.file.get_uri())}'")
          raise
        logging.info(f"==/ {decode_uri(dst.file.get_uri())}")
        on_operation(src.file, SyncRecordOp.REFRESH_METADATA, None)

    if time.time() - progress_last >= 1:
      progress_operation_show(len(stack), done)
      progress_last = time.time()
    
    # See if there are any more matchers that should be extracted from this set of files, such as looking for a
    # '.gitignore' file.
    #
    # Note that any discovered Matchers will also be applied to subdirectories.
    # This is the current behaviour but may change in future or per-Matcher.
    def get_exclude_matchers_from_finders(entries: list[FileInfoProvider], path: Gio.File):
      result_with_none = [f.matcher_for_path(entries, path) for f in sync_op.exclude_matcher_finders]
      return [m for m in result_with_none if m]

    new_src_matchers = get_exclude_matchers_from_finders(src_files, src)
    if new_src_matchers:
      logging.debug("Discovered a new set of exclusions: %s",
                    ','.join([m.description for m in new_src_matchers]))
      
    exclude_final_src = exclude_src + new_src_matchers

    # Note that 'src_files' is used as input here, as only .gitignore files (for example) on the source side are
    # checked. However, a set of "right-side"/destination matchers should also be generated (with 'dst' as the base
    # dir in that case) so that files can be properly excluded from the right according to these rules.
    #
    # The Matchers for both src and dst are basically created twice from the same set of files, but this is ok to keep
    # the code complexity down.
    exclude_final_dst = \
      exclude_dst + get_exclude_matchers_from_finders(src_files, src)

    src_diff_dirs = Diff(src_dirs, dst_dirs, True, sync_op.size_only, sync_op.compare_inodes, 
                         sync_op.compare_csum, sync_op.compare_ctimes, exclude_final_src, exclude_final_dst)
    src_diff = Diff(src_files, dst_files, False, sync_op.size_only, sync_op.compare_inodes, 
                    sync_op.compare_csum, sync_op.compare_ctimes, exclude_final_src, exclude_final_dst)

    if any(diff.is_dirty() for diff in [src_diff_dirs, src_diff]):
      logging.debug("Sync required at %s", decode_uri(dst.get_uri()))
      logging.debug("Active exclusions:\n  %s", '\n  '.join(m.description for m in exclude_final_src))

    if src_diff_dirs.is_dirty() or src_diff_dirs.excluded_is:
      logging.debug("Diff report for %s", decode_uri(dst.get_uri()))
      logging.debug(src_diff_dirs.describe() + "\n")

    # Delete dirs present in destination but missing in source.
    for missing in src_diff_dirs.missing:
      delete_recurse(missing.entry, sync_op.dry_run, on_operation)

    # Perform name-ordered depth-first traversal of extra and matching source dirs.
    # Depth-first is sensible as it reduces the size of the stack.
    dirs_to_traverse = itertools.chain(
      reversed(src_diff_dirs.extra) if src_diff_dirs.is_dirty() else [],
      (s for s, _ in reversed(src_diff_dirs.same))
    )
        
    for d in dirs_to_traverse:
      stack.append((d.entry, dst.with_name(d.entry.get_name()), exclude_final_src, exclude_final_dst))
        
    if src_diff.is_dirty() or src_diff.excluded_is:
      logging.debug(src_diff.describe() + "\n")
      
    if src_diff.is_dirty():
      for extra in src_diff.extra:
        copy_file_to_dir(extra.entry, dst, False, sync_op.dry_run,
                         sync_op.compare_csum_on_copy or sync_op.compare_csum, on_operation)

      for changed_src, changed_dst in src_diff.changed:
        copy_file(changed_src.entry, changed_dst.entry, True, sync_op.dry_run,
                  sync_op.compare_csum_on_copy or sync_op.compare_csum, on_operation)

      for missing in src_diff.missing:
        delete_recurse(missing.entry, sync_op.dry_run, on_operation)

    # Refresh metadata for same entries
    for samel, samer in itertools.chain(src_diff_dirs.same, src_diff.same):
      needs_checksum = sync_op.compare_csum and samel.entry.get_file_type() != Gio.FileType.DIRECTORY
      
      on_operation(samel.entry.file, SyncRecordOp.REFRESH_METADATA,
                   samel.entry.get_checksum() \
                     if needs_checksum \
                     else (samel.entry.get_checksum_if_calculated() or samer.entry.get_checksum_if_calculated()))
        
    done += len(src_files)
  
  return done


def delete_recurse(info: FileInfoProvider, dry_run: bool, on_operation: OnFileOperation):
  """Delete the given file or directory, and all files and directories beneath it if applicable."""

  def children_get(file: Gio.File, info: FileInfoProvider):
    if info.get_file_type() == Gio.FileType.DIRECTORY:
      return list(
        file.enumerate_children(
          ','.join([Gio.FILE_ATTRIBUTE_STANDARD_TYPE, Gio.FILE_ATTRIBUTE_STANDARD_NAME]),
          Gio.FileQueryInfoFlags.NONE
        )
      )
    else:
      return []

  file = info.file
  
  stack = [(file, info, children_get(file, info))]

  while stack:
    file, info, children = stack.pop()
    
    if children:
      child_info = children.pop()
      
      stack.append((file, info, children))

      child_file = file_at(file, child_info.get_name())
      stack.append((child_file, child_info, children_get(child_file, child_info)))
    else:
      logging.info(
        f"{'X/' if info.get_file_type() == Gio.FileType.DIRECTORY else 'X'} {decode_uri(file.get_uri())}"
      )
      
      if not dry_run:
        on_operation(file, SyncRecordOp.DELETE, None)
        file.delete()


def compare_file_contents(left: FileInfoProvider, right: FileInfoProvider) -> tuple[int|None, int|None]:
  results: list[int|None] = []

  for f in [left, right]:
    try:
      digest = f.get_checksum()
    except GioSyncNotFound:
      if not f.is_file_existence_definitive():
        results.append(None)
        continue
      else:
        raise
      
    results.append(digest)

  return results[0], results[1]


def copy_file(src_file: FileInfoProvider, dst_file: FileInfoProvider, overwrite: bool, dry_run: bool,
              checksum: bool, on_operation: OnFileOperation):
  
  assert(src_file.get_file_type() != Gio.FileType.DIRECTORY)

  # If it can't be known if files really exist on the destination (as with sync db) then force overwrite always.
  overwrite = overwrite or not dst_file.is_file_existence_definitive()

  src_checksum = None
  dst_checksum = None

  if checksum:
    # Always calculate source file checksum so it's available for the journal if sync db is used.
    src_file.get_checksum()
  
  if overwrite and checksum:
    src_checksum, dst_checksum = compare_file_contents(src_file, dst_file)

    file_content_is_same = src_checksum == dst_checksum
    
    if file_content_is_same:
      logging.info(
        f"{decode_uri(src_file.get_uri())} == {decode_uri(dst_file.get_uri())}"
      )
      on_operation(src_file.file, SyncRecordOp.REFRESH_METADATA, src_checksum)
      return
    
  logging.info(
    f"{decode_uri(src_file.get_uri())} {'+>' if overwrite else '->'} {decode_uri(dst_file.get_uri())}"
  )

  if not dry_run:
    with ProgressDisplay(message='Transferring') as progress:
      try:
        src_file.file.copy(
          dst_file.file,
          Gio.FileCopyFlags.OVERWRITE if overwrite else Gio.FileCopyFlags.NONE,
          None,
          progress.callback()
        )
        on_operation(src_file.file, SyncRecordOp.CREATE_OR_UPDATE, src_checksum)
      except GLib.GError:
        logging.error(f"Error copying file {src_file.get_uri()} -> {dst_file.get_uri()}")
        raise

      
def copy_file_to_dir(src_file: FileInfoProvider, dst_path: FileInfoProvider, overwrite: bool, dry_run: bool,
                     checksum: bool, on_operation: OnFileOperation):
  """Copy a single file while keeping its filename the same at the destination.

  :param src_file: The path to the file to be copied.
  :param dst_path: The path to the directory where the file should be copied to.
                   Note that the filename of src_file will be appended to this path.
  """
  copy_file(src_file, dst_path.with_name(src_file.get_basename()), overwrite, dry_run,
            checksum, on_operation)

  
  
