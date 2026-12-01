#!/usr/bin/env python3
"""Make use of the Gnome Gio library and GVFS to sync file paths.

This program is particularly intended to be useful in syncing across MTP
devices. It can be handy when all other MTP syncing methods, such as using
FUSE filesystems and rsync, don't work for the device.

Please note that only regular files will be considered for transfers. If 'src'
or 'dst' points to a symlink then those links will be followed, however, no
symlinks will be followed in the child hierarchy.


NOTE ON IGNORING FILES

Ignored files that are already synced are left alone and not deleted from
the destination.

"""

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

# Examples of using the GIO library can be seen here:
# https://github.com/GNOME/glib/blob/main/gio/gio-tool-copy.c
import gi

gi.require_version("Gio", "2.0")
gi.require_version("GLib", "2.0")
from gi.repository import Gio # type: ignore
from gi.repository import GLib # type: ignore

from .gio import decode_uri, files_and_dirs_get, progress_operation_show, FileInfoProviderGio, GioSyncNotFound
from .matcher import MatcherGitignore
from .matcher_finder import MatcherFinderGitignore
from .sync_db import FileInfoProviderSyncDb, SyncDb, SyncJournal, SyncMetadata, SyncRecord, SyncRecordOp
from .sync_operation import SyncOperation, sync_recurse

import argparse
import logging


def list_recurse(path: Gio.File):
  stack = [path]

  while stack:
    path = stack.pop()
    
    try:
      files, dirs = files_and_dirs_get(path, [], set(), False)
    except GioSyncNotFound:
      logging.warning(f"File disappeared: `{decode_uri(path.get_uri())}'")
      continue
    except GLib.GError as e:
      logging.warning("%s", e)
      continue
      
    for info in files:
      print(decode_uri(info.file.get_uri()))

    stack.extend(list(reversed(dirs)))

def main():
  parser = argparse.ArgumentParser(
    formatter_class=argparse.RawDescriptionHelpFormatter,
    description=__doc__
  )

  parser.add_argument('src',
                      help="GVfs URI of source of sync operation. May point to a file or a directory.")
  parser.add_argument('dst',
                      nargs='?',
                      help="GVfs URI of destination directory of sync operation. "
                           "If not given, then list source files to stdout.")
  parser.add_argument('--dry-run',
                      action='store_true',
                      help="Just describe what would be done, but don't make changes")
  parser.add_argument('--sync-db',
                      help="If given, then a 'sync database' is stored at this location and can be used to speed "
                           "up difference checks by caching source file metadata for later one-way sync runs."
                      )
  parser.add_argument('--checksum',
                      action=argparse.BooleanOptionalAction,
                      default=False,
                      help="Use file contents hash to detect changes, and to skip copies of identical files.")
  parser.add_argument('--checksum-on-copy',
                      action=argparse.BooleanOptionalAction,
                      default=None,
                      help="Similar to --checksum, but not used to check if files have changed, only if copy of "
                      "content-identical files with differing change metadata can be skipped.")
  parser.add_argument('--ctimes',
                      action=argparse.BooleanOptionalAction,
                      default=None,
                      help="Uses 'ctime' metadata (change time) to detect file changes. "
                      "Intended for use with --sync-db option, and defaults to true there.")
  parser.add_argument('--inodes',
                      action=argparse.BooleanOptionalAction,
                      default=None,
                      help="Compare inodes where possible and copy if they differ. "
                           "Intended for use with --sync-db option, and defaults to true there.")
  parser.add_argument('--size-only',
                      action=argparse.BooleanOptionalAction,
                      default=False,
                      help="Only consider file size and not time when detecting changes. Useful when copying to/from "
                           "MTP sources.")
  parser.add_argument('--case-insensitive-protect',
                      action=argparse.BooleanOptionalAction,
                      default=None,
                      help="If the dest filesystem is case insensitive and the source is not, errors can occur during "
                           "file operations. This option will cause an error to be raised if a potential problem "
                           "is found. MTP is protected by default.")
  parser.add_argument('--ignore',
                      nargs='*',
                      default=[],
                      help="A '.gitignore' format ignore spec that's used to exclude files from syncing.")
  parser.add_argument('--ignore-file',
                      nargs='*',
                      default=[],
                      help="GVfs URI of a '.gitignore' file that's used to exclude files from syncing.")
  parser.add_argument('--gitignore',
                      action='store_true',
                      help="If given, then any '.gitignore' files found in the synced source directories will be "
                           "applied to files in that directory and its subdirectories."
                      )
  parser.add_argument('--verbose', action='store_true')

  args = parser.parse_args()

  logging.basicConfig(
    format='%(message)s',
    level=logging.DEBUG if args.verbose else logging.INFO
  )

  if args.dst:
    sync_op = SyncOperation(
      src=args.src,
      dst=args.dst,
      compare_csum=args.checksum,
      compare_csum_on_copy=args.checksum_on_copy,
      compare_inodes=args.inodes or (args.inodes is None and args.sync_db is not None),
      compare_ctimes=args.ctimes or (args.ctimes is None and args.sync_db is not None),
      dry_run=args.dry_run,
      size_only=args.size_only,
      case_insensitive_protect=False,
      exclude_src=[],
      exclude_dst=[],
      exclude_matcher_finders=[]
    )

    src_gio = Gio.File.new_for_commandline_arg(sync_op.src)
    dst_gio = Gio.File.new_for_commandline_arg(sync_op.dst)
  
    case_insensitive_schemes = ['mtp']
  
    sync_op.case_insensitive_protect = \
      args.case_insensitive_protect == True or \
      (args.case_insensitive_protect is None and
       src_gio.get_uri_scheme() not in case_insensitive_schemes and
       dst_gio.get_uri_scheme() in case_insensitive_schemes
      )

    logging.info("Case insensitivity protection is %s", "on" if sync_op.case_insensitive_protect else "off")

    # Work out exclusion matchers
    
    if args.ignore:
      full_ignore_list = '\n'.join(args.ignore)
      logging.info("Excluding files matching gitignore spec:\n  %s", '\n  '.join(full_ignore_list.split()))
      sync_op.exclude_src.append(MatcherGitignore.from_text(full_ignore_list, src_gio))
      sync_op.exclude_dst.append(MatcherGitignore.from_text(full_ignore_list, dst_gio))

    for f in args.ignore_file:
      logging.info("Excluding files matching gitignore spec in file '%s'", f)
      sync_op.exclude_src.append(MatcherGitignore.from_file(Gio.File.new_for_commandline_arg(f), src_gio))
      sync_op.exclude_dst.append(MatcherGitignore.from_file(Gio.File.new_for_commandline_arg(f), dst_gio))

    if args.gitignore:
      logging.info("Excluding anything matched by any of the source paths' \".gitignore\" files")
      sync_op.exclude_matcher_finders.append(MatcherFinderGitignore())

    # Run sync
    if args.sync_db:
      logging.info(f"Reading journal/db from path `{args.sync_db}`")

      journal = SyncJournal(open(args.sync_db, "a+"))

      # Add root of sync path to journal (and ultimately db.)
      dst_record = SyncRecord.from_file(
        src_gio,
        SyncRecordOp.CREATE_OR_UPDATE,
        src_gio,
        None
      )

      journal.add_record(dst_record)
      
      db = SyncDb.from_journal(journal, SyncMetadata(src_path=sync_op.src,dst_path=sync_op.dst))

      db.update_record(dst_record)

      def update_journal_on_operation(src_or_dst: Gio.File, op: SyncRecordOp, csum: int|None):
        # Metadata is taken preferably from the source file, unless it doesn't exist.
        # The source file will not exist if the operation is DELETE.
        # In that case, the metadata is just for curiosity.
        assert (op == SyncRecordOp.DELETE and
                (src_or_dst.get_uri().startswith(dst_gio.get_uri()) or src_or_dst.equal(dst_gio))) or \
               (op in [SyncRecordOp.CREATE_OR_UPDATE, SyncRecordOp.REFRESH_METADATA]
                and (src_or_dst.get_uri().startswith(src_gio.get_uri()) or src_or_dst.equal(src_gio))), \
               (op, src_or_dst.get_uri())
        
        record = SyncRecord.from_file(
          dst_gio if op == SyncRecordOp.DELETE else src_gio,
          op,
          src_or_dst,
          csum
        )

        if op == SyncRecordOp.DELETE:
          db.delete_record(record)
          journal.add_syncrecord(record)
        else:
          if db.update_record(record):
            journal.add_syncrecord(record)

      assert db.sync
      if not db.sync.is_complete:
        logging.info("Note: sync db is new or only partially built; destination metadata queries will be required.")
      
      total = sync_recurse(FileInfoProviderGio(src_gio),
                           FileInfoProviderSyncDb(db, dst_gio, dst_gio, ''),
                           sync_op, update_journal_on_operation)

      journal.close()

      db.write(args.sync_db)

      # Note that `write' is expected to mark the db as complete, so that cached dir entry metadata can be used next run.
      assert db.sync.is_complete
      
    else:
      total = sync_recurse(
        FileInfoProviderGio(Gio.File.new_for_commandline_arg(sync_op.src)),
        FileInfoProviderGio(Gio.File.new_for_commandline_arg(sync_op.dst)),
        sync_op
      )
      
    progress_operation_show(0, total)
      
    logging.info("Done")
  else:
    list_recurse(Gio.File.new_for_commandline_arg(args.src))
  

if __name__ == '__main__':
  main()
