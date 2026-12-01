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
from gi.repository import Gio # type: ignore

from .gio import FileInfoProvider
from .matcher import Matcher, MatcherGitignore

import abc


class MatcherFinder(abc.ABC):
  """Given a path and the list of files at that path, return a Matcher that applies to the files, if any.

  If no Matcher applies, then MatcherNever should be returned.

  Some matchers are sensitive to the 'base dir' as an input, such as the .gitignore matcher. In that case, it affects
  how ignore specs starting with a slash are interpreted.
  """

  @abc.abstractmethod
  def matcher_for_path(self, entries: list[FileInfoProvider], base_dir: Gio.File) -> Matcher | None:
    return None


class MatcherFinderGitignore(MatcherFinder):

  def matcher_for_path(self, entries: list[FileInfoProvider], base_dir: Gio.File):
    for e in entries:
      if e.get_name() == ".gitignore":
        return MatcherGitignore.from_file(e.file, base_dir)

    return None
