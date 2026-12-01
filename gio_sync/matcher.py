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
from .gio import FileInfoProvider

import py_walk

import abc

from gi.repository import Gio # type: ignore


class Matcher(abc.ABC):
  """Provides methods for matching against files by some criteria, such as checking against lists of exclusions."""
  
  @abc.abstractmethod
  def is_match(self, info: FileInfoProvider):
    return False

  @property
  @abc.abstractmethod
  def description(self) -> str:
    return ""

  
class MatcherGitignore(Matcher):
  """Checks if a given file matches a .gitignore spec."""

  @staticmethod
  def from_file(file: Gio.File, base_dir: Gio.File):
    data, error = file.load_bytes()
    return MatcherGitignore(
      py_walk.get_parser_from_text(data.get_data().decode('utf-8'), base_dir.get_path()),
      f".gitignore file at '{file.get_path()}'"
    )

  @staticmethod
  def from_text(text: str, base_dir: Gio.File):
    return MatcherGitignore(
      py_walk.get_parser_from_text(text, base_dir.get_path()),
      f"gitignore spec '{text}'"
    )
  
  def __init__(self, pywalk_parser, desc: str):
    self.pywalk_parser = pywalk_parser
    self.desc = desc
    
  def is_match(self, info: FileInfoProvider):
    return self.pywalk_parser.match(info.get_path())

  @property
  def description(self):
    return self.desc
