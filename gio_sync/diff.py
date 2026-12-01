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

from .gio import file_at, FileInfoProvider
from .matcher import Matcher

class FileEntryComparable:
  """Wrapper class around Gio.FileInfo that allows comparison by filename, so it can be easily used in sets,
  etc."""

  entry: FileInfoProvider
  
  def __init__(self, entry: FileInfoProvider):
    self.entry = entry

  def __eq__(self, rhs) -> bool:
    return self.entry.get_name() == rhs.entry.get_name()
  
  def __lt__(self, rhs) -> bool:
    return self.entry.get_name() < rhs.entry.get_name()
  
  def __hash__(self) -> int:
    return hash(self.entry.get_name())

  
FileNameToFileEntryComparable = dict[str, FileEntryComparable]

def comparable_file_name_map(files: list[FileInfoProvider]) -> FileNameToFileEntryComparable:
  """Given a list of Gio.Files, returns a map of the files' names to the FileEntry objects."""
  return { f.get_name(): FileEntryComparable(f) for f in files }

class Diff:
  """Given two maps of file names to a list of FileEntryComparable (wrapped Gio.FileInfo) objects found at a
  particular path, creates a report detailing which files are missing, changed or added in the 'right' path as
  compared to 'left'.

  :param is_dir: True if the lists consist of only directories, or False if they consist of only files.
  """
  
  changed: set[tuple[FileEntryComparable, FileEntryComparable]]
  excluded_with_matchers: list[tuple[FileInfoProvider, list[Matcher]]]
  compare_csum: bool
  compare_ctimes: bool
  compare_inodes: bool

  
  def __init__(self,
               entries_left: list[FileInfoProvider], entries_right: list[FileInfoProvider], is_dir: bool,
               size_only: bool, compare_inodes: bool, compare_csum: bool, compare_ctimes: bool,
               exclude_matchers_left: list[Matcher], exclude_matchers_right: list[Matcher]):
    
    def sorted_list(x):
      return list(sorted(x, key=lambda i: i.entry.get_name()))

    def is_changed(l: FileEntryComparable, r: FileEntryComparable):
      # Most filesystems don't record useful information in directory metadata about whether a change has
      # happened to a file inside the directory.
      if is_dir:
        return False
      
      size_diff = l.entry.get_size() != r.entry.get_size()

      if size_only:
        time_diff = False
      else:
        time_l = l.entry.get_modification_date_time()
        time_r = r.entry.get_modification_date_time()
        assert(time_l)
        assert(time_r)

        time_diff = GLib.DateTime.compare(time_l, time_r) > 0

      if compare_inodes \
         and l.entry.has_attribute(Gio.FILE_ATTRIBUTE_UNIX_INODE) \
         and r.entry.has_attribute(Gio.FILE_ATTRIBUTE_UNIX_INODE):
        inode_diff = l.entry.get_inode() != r.entry.get_inode()
      else:
        inode_diff = False

      if compare_ctimes \
         and l.entry.has_attribute(Gio.FILE_ATTRIBUTE_TIME_CHANGED) \
         and r.entry.has_attribute(Gio.FILE_ATTRIBUTE_TIME_CHANGED):
        ctime_diff = l.entry.get_metadata_change_time() != r.entry.get_metadata_change_time()
      else:
        ctime_diff = False
        
      # Use a lambda so this is lazily evaluated only if others fail.
      def csum_diff():
        return compare_csum and l.entry.get_checksum() != r.entry.get_checksum()

      return size_diff or time_diff or inode_diff or ctime_diff or csum_diff()

    # Handle file exclusion
    def exclude_entries_and_report(entries: list[FileInfoProvider], exclude_matchers: list[Matcher]):
      excluded_with_matchers: list[tuple[FileInfoProvider, list[Matcher]]] = []
      entries_not_excluded: list[FileInfoProvider] = []
      
      for entry in entries:
        matched = [m for m in exclude_matchers if m.is_match(entry)]
        if matched:
          excluded_with_matchers.append((entry, matched))
        else:
          entries_not_excluded.append(entry)

      return entries_not_excluded, excluded_with_matchers

    entries_not_excluded_left, self.excluded_with_matchers = \
      exclude_entries_and_report(entries_left, exclude_matchers_left)

    # Important to also remove excluded entries from the right side, as if this isn't done then already-synced files
    # that are excluded will be deleted. This is possibly unsafe. A commandline option may be added to allow this
    # behaviour in future.
    entries_not_excluded_right, _ = \
      exclude_entries_and_report(entries_right, exclude_matchers_right)
    
    left = comparable_file_name_map(entries_not_excluded_left)
    right = comparable_file_name_map(entries_not_excluded_right)
    
    leftfiles = set(left.values())
    rightfiles = set(right.values())

    extra = leftfiles.difference(rightfiles)
    self.extra = sorted_list(extra)
    
    self.missing = sorted_list(rightfiles.difference(leftfiles))

    self.changed = set()
    
    # Most filesystems don't record useful information in directory metadata about whether a change has
    # happened to a file inside the directory.
    if not is_dir:
      for l in leftfiles:
        r = right.get(l.entry.get_name())
        if r and is_changed(l, r):
          self.changed.add((l, r))

    changed_left = { l[0] for l in self.changed }
    same_files_left = sorted_list(leftfiles.difference(extra.union(changed_left)))
    self.same = [(l, right[l.entry.get_name()]) for l in sorted_list(same_files_left)]

    self.compare_csum = compare_csum
    self.compare_ctimes = compare_ctimes
    self.compare_inodes = compare_inodes
    
  def is_dirty(self):
    return self.extra or self.missing or self.changed

  def describe(self):
    lf = '\n'

    def change_info(l, r):
      infos = [f"size {l.entry.get_size()} vs. {r.entry.get_size()}"]

      assert l.entry.has_attribute(Gio.FILE_ATTRIBUTE_TIME_MODIFIED)
      assert r.entry.has_attribute(Gio.FILE_ATTRIBUTE_TIME_MODIFIED)
      infos.append(
        f"time {GLib.DateTime.format_iso8601(l.entry.get_modification_date_time())} "
        f"vs {GLib.DateTime.format_iso8601(r.entry.get_modification_date_time())}"
      )

      if self.compare_ctimes:
        if l.entry.has_attribute(Gio.FILE_ATTRIBUTE_TIME_CHANGED) and \
           r.entry.has_attribute(Gio.FILE_ATTRIBUTE_TIME_CHANGED):
          infos.append(f"inode {l.entry.get_metadata_change_time()} vs. {r.entry.get_metadata_change_time()}")
          
      if self.compare_inodes:
        if l.entry.has_attribute(Gio.FILE_ATTRIBUTE_UNIX_INODE) and \
           r.entry.has_attribute(Gio.FILE_ATTRIBUTE_UNIX_INODE):
          infos.append(f"inode {l.entry.get_inode()} vs. {r.entry.get_inode()}")
          
      if self.compare_csum:
        infos.append(f"csum {l.entry.get_checksum_if_calculated()} vs. {r.entry.get_checksum_if_calculated()}")
        
      return ", ".join(infos)
    
    return f"""Extra:
{lf.join([f.entry.get_name() for f in self.extra])}
Missing:
{lf.join([f.entry.get_name() for f in self.missing])}
Changed:
{lf.join([f"{l.entry.get_name()} ({change_info(l, r)})" for l, r in self.changed])}
Same:
{lf.join([f"{l.entry.get_name()} ({change_info(l, r)})" for l, r in self.same])}
Excluded:
{lf.join([f"{e.get_name()} because of {','.join([m.description for m in ms])}" for e, ms in self.excluded_with_matchers])}
    """

  @property
  def excluded_is(self):
    return len(self.excluded_with_matchers) > 0
