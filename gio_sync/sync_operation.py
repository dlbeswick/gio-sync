from gi.repository import Gio # type: ignore
from .matcher import Matcher
from .matcher_finder import MatcherFinder

from dataclasses import dataclass

@dataclass 
class SyncOperation:
  src: Gio.File
  dst: Gio.File
  dry_run: bool
  size_only: bool
  case_insensitive_protect: bool
  exclude_src: list[Matcher]
  exclude_dst: list[Matcher]
  exclude_matcher_finders: list[MatcherFinder]
