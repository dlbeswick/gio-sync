#!/usr/bin/env python3
"""
gio-sync: Make use of the Gnome Gio library and GVFS to sync file paths.
Copyright (C) 2023 David Beswick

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

import io
import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path, PurePath


# One of:
# (path, contents, modtime seconds)
# (path, contents)
# path
TestFileInfo = list[tuple[str, str, int]]|list[tuple[str, str]]|list[str]    


def run_ignore_fail(*args):
  args_final = ["python", "-m", "gio_sync.gio_sync", "--verbose"] + list(args)
  print("RUN ", args_final)
  result = subprocess.run(args_final, capture_output=True, universal_newlines=True)
  print("\n\nSTDOUT:\n" + result.stdout)
  print("\n\nSTDERR:\n" + result.stderr)
  return result

def run_expect_fail(*args):
  result = run_ignore_fail(*args)
  assert result.returncode != 0
  return result

def run(*args):
  result = run_ignore_fail(*args)
  assert result.returncode == 0
  return result

def make_test_files(src_dir, srcs: TestFileInfo, dst_dir, dsts: TestFileInfo):
  def make_dir_or_file(base, path_or_tuple):
    match path_or_tuple:
      case (path, contents, secs):
        f = path
        contents_to_write = contents
        modtime = secs
      case (path, contents):
        f = path
        contents_to_write = contents
        modtime = None
      case single_path:
        f = single_path
        contents_to_write = None
        modtime = None
    
    p = Path(base, f)
    if '.' in p.name:
      print("Make file", p)
      p.parent.mkdir(parents=True, exist_ok=True)
      if contents_to_write:
        print("  Contents:\n  @ ", '\n  @ '.join(contents_to_write.split("\n")))
        p.write_text(contents_to_write)
      else:
        p.touch()

      if modtime is not None:
        os.utime(p, times=(0, modtime))
    else:
      print("Make dir", p)
      p.mkdir(parents=True, exist_ok=True)
    
  for f in srcs:
    make_dir_or_file(src_dir, f)

  for f in dsts:
    make_dir_or_file(dst_dir, f)

  return srcs, dsts


def print_tree(path):
  for dir, dirs, files in os.walk(path):
    for d in dirs:
      print(f"{Path(dir,d)}/")
    for file in files:
      print(Path(dir,file))

      
class Test(unittest.TestCase):

  def check_files(self,
                  src_dir,
                  srcs: TestFileInfo,
                  dst_dir,
                  expected: TestFileInfo|None = None,
                  check_mtimes = False):

    expected_final: list[str] = []
    
    if expected == None:
      expected = srcs
      
    for i in expected:
      match i:
        case (path, _, _):
          expected_final.append(path)
        case (path, _):
          expected_final.append(path)
        case single_path:
          expected_final.append(single_path)
      
    output_files = []
    for dir, dirs, files in os.walk(dst_dir):
      for file in files:
        relative = PurePath(dir, file).relative_to(dst_dir).as_posix()
        output_files.append((Path(src_dir, relative), Path(dst_dir, relative), relative))

    self.assertEqual(set(expected_final), {r for src, dst, r in output_files})
    print("All expected files are present.")

    for src, dst, _ in output_files:
      with open(src) as src_io:
        with open(dst) as dst_io:
          self.assertEqual(src_io.read(), dst_io.read(), f"File {dst} has content mismatch")
    print("All file content matches.")

    if check_mtimes:
      for src, dst, _ in output_files:
        self.assertLessEqual(
          src.stat().st_mtime_ns, dst.stat().st_mtime_ns, f"File {dst} has unexpected mtime"
        )
      print("All file modification times are >= source.")
    
  def run_and_check_files(self, src_dir, srcs, dst_dir, dsts, expected_dsts=None, *postargs):
    srcs, dsts = make_test_files(src_dir, srcs, dst_dir, dsts)
    run(src_dir, dst_dir, *postargs)
    self.check_files(src_dir, srcs, dst_dir, expected_dsts)
    return srcs, dsts

    
  def test_recurse(self):
    with tempfile.TemporaryDirectory() as src:
      test_input_files = [
        "0.txt",
        "1/1.txt",
        "1/2/2.txt",
        "1/2/3/3.txt"
      ]
      
      self.run_and_check_files(src, test_input_files, Path(src, "out"), [])

  def test_delete(self):
    with tempfile.TemporaryDirectory() as src:
      with tempfile.TemporaryDirectory() as dst:
        self.run_and_check_files(
          src,
          [
            "0.txt",
            "1/1.txt",
            "1/11.txt"
          ],
          dst,
          [
            "0.txt",
            "1/1.txt",
            "1/2/2.txt",
            "1/2/3/3.txt",
            "2",
            "3/4"
          ]
        )
        
  def test_change(self):
    with tempfile.TemporaryDirectory() as src:
      with tempfile.TemporaryDirectory() as dst:
        srcs, dsts = make_test_files(
          src,
          [
            "0.txt",
            "1/1.txt",
            "1/11.txt",
            "1/2/3/3change.txt"
          ],
          dst,
          [
            "0.txt",
            "1/1.txt",
            "1/2/2.txt",
            "1/2/3/3change.txt"
          ]
        )

        with open(Path(src, "1/2/3/3change.txt"), "w") as io:
          io.write("new data in the file")

        # Will also test:
        # * Infinite recursion due to output path being child of source path.
        # * Creation of output directory when it doesn't exist.
        run('--no-checksum', src, dst)
          
        self.check_files(src, srcs, dst)

        # Test size change without timestamp change
        with open(Path(src, "1/2/3/3change.txt"), "w") as io:
          io.write("new data in the file 2")

        os.utime(Path(src, "1/2/3/3change.txt"), times=(0, 0))
        os.utime(Path(dst, "1/2/3/3change.txt"), times=(0, 0))
        run(src, dst)

        self.check_files(src, srcs, dst)
        
        # Test mtime change detection
        os.utime(Path(src, "1/2/3/3change.txt"), times=(0, 1))
        os.utime(Path(dst, "1/2/3/3change.txt"), times=(0, 0))

        run(src, dst)
        
        self.check_files(src, srcs, dst)
        
        # Test --size-only
        os.utime(Path(src, "1/2/3/3change.txt"), times=(0, 1))
        os.utime(Path(dst, "1/2/3/3change.txt"), times=(0, 0))

        run('--no-inode', '--size-only', src, dst)
        
        self.assertEqual(0, Path(dst, "1/2/3/3change.txt").stat().st_mtime_ns,
                         "Src file should not have been copied to dest as timestamp changes without size")
        
  def test_single_file(self):
    with tempfile.TemporaryDirectory() as src:
      with tempfile.TemporaryDirectory() as dst:
        srcs, _ = make_test_files(src, ["0.txt"], dst, [])

        run(f"{src}/0.txt", dst)
          
        self.check_files(src, srcs, dst)

  def test_non_existent_single_file(self):
    with tempfile.TemporaryDirectory() as src:
      with tempfile.TemporaryDirectory() as dst:
        srcs, _ = make_test_files(src, [], dst, ["delete.txt"])

        result = run_expect_fail(f"{src}/delete.txt", dst)
        self.assertIn(result.stdout, "No such file")
    
  def test_case_insensitive_protected(self):
    with tempfile.TemporaryDirectory() as src:
      with tempfile.TemporaryDirectory() as dst:
        srcs, _ = make_test_files(src, ["file0.txt", "File0.txt"], dst, ["file0.txt"])

        result = run_expect_fail("--case-insensitive-protect", src, dst)
        self.assertIn(result.stdout, "differ only by case")

  def test_ignore(self):
    with tempfile.TemporaryDirectory() as src:
      test_input_files = [
        "0.txt",
        "ignore_1.txt",
        "ignore_2.txt",
        "exclude_3.txt",
      ]
      
      self.run_and_check_files(src, test_input_files, Path(src, "out"), [], ["0.txt"], '--ignore', 'ignore*', 'exclude*')

  def test_ignore_file(self):
    with tempfile.TemporaryDirectory() as src:
      test_input_files = [
        (".gitignore", "/ignore*\n*exclude*"),
        "0.txt",
        "ignore_1.txt",
        "ignore_2.txt",
        "exclude_3.txt",
      ]
      
      self.run_and_check_files(src, test_input_files, Path(src, "out"), [], ["0.txt", ".gitignore"],
                               '--ignore-file', Path(src, ".gitignore"))
      
  def test_gitignore(self):
    with tempfile.TemporaryDirectory() as src:
      test_input_files = [
        (".gitignore", "/ignore*\n*exclude*"),
        "0.txt",
        "ignore_1.txt",
        "ignore_2.txt",
        "please_exclude_me.txt",
        "ignore_this_directory/ignored_child.txt",
      ]
      
      self.run_and_check_files(src, test_input_files, Path(src, "out"), [], ["0.txt", ".gitignore"],
                               '--gitignore')

  def test_recursive_gitignore(self):
    with tempfile.TemporaryDirectory() as src:
      test_input_files = [
        (".gitignore", "ignore*\n/*rootignore*"),
        "0.txt",
        "ignore_1.txt",
        "rootignore_2.txt",
        "don't_exclude_me.txt",
        ("child_with_gitignore/.gitignore", "exclude*"),
        "child_with_gitignore/exclude_me.txt",
        "child_with_gitignore/ignore_me.txt",
        "child_with_gitignore/child2/exclude_me_also.txt",
        "child_with_gitignore/child2/do_not_rootignore_me_i'm_not_root.txt"
      ]
      
      self.run_and_check_files(src, test_input_files, Path(src, "out"), [],
                               ["0.txt",
                                ".gitignore",
                                "don't_exclude_me.txt",
                                "child_with_gitignore/.gitignore",
                                "child_with_gitignore/child2/do_not_rootignore_me_i'm_not_root.txt"],
                               '--gitignore')

  def test_syncdb(self):
    with tempfile.TemporaryDirectory() as src:
      with tempfile.TemporaryDirectory() as dst:
        file_src = Path(src, "in")
        
        srcs, _ = self.run_and_check_files(
          file_src,
          [
            ("subdir/0.txt", "SAME CONTENTS", 1)
          ],
          dst,
          [],
          None,
          '--sync-db', Path(src, "syncdb.json")
        )

        with open(Path(src, "syncdb.json")) as f:
          print(f.read())

        print("APPENDING JOURNAL")
        
        with open(Path(src, "syncdb.json"), "a+") as f:
          extra_dst_files = [
            {
              "ctime": "1796453516",
              "ftype": "f",
              "inode": "20120",
              "mtime": "1796453516",
              "operation": "cu",
              "size": "0",
              "path": "subdir/extra.txt"
            },
            {
              "ctime": "1796453516",
              "ftype": "d",
              "inode": "20120",
              "mtime": "1796453516",
              "operation": "cu",
              "size": "0",
              "path": "subdir_extra"
            },
            {
              "ctime": "1796453516",
              "ftype": "f",
              "inode": "20120",
              "mtime": "1796453516",
              "operation": "cu",
              "size": "0",
              "path": "subdir_extra/extra.txt"
            }
          ]

          for r in extra_dst_files:
            json.dump(r, f)
            p = Path(dst, r['path'])
            if r["ftype"] == 'd':
              print(f"MAKE DIR {p}")
              os.mkdir(p)
            else:
              print(f"MAKE FILE {p}")
              with open(p, 'w') as _:
                pass
            f.write("\n")

        print_tree(dst)
            
        print(Path(src, "syncdb.json").read_text())

        os.utime(Path(file_src, "subdir/0.txt"), times=(0, 2))
          
        result = run(file_src, dst, '--sync-db', Path(src, "syncdb.json"))

        # Just set the dst time to match the src so check_files passes the mod time check
        os.utime(Path(dst, "subdir/0.txt"), times=(0, 2))
        
        self.check_files(file_src, srcs, dst)
          
        print(Path(src, "syncdb.json").read_text())

        # Ensure that hash check worked
        self.assertIn(result.stdout, f"file://{file_src}/subdir/0.txt == file://{dst}/subdir/0.txt")

        os.unlink(Path(file_src, "subdir/0.txt"))
        with open(Path(file_src, "subdir/0.txt"), 'w') as io:
          io.write('DIFF CONTENTS')
        
        os.utime(Path(file_src, "subdir/0.txt"), times=(0, 2))

        result = run(file_src, dst, '--checksum', '--no-inode', '--sync-db', Path(src, "syncdb.json"))
        print(Path(src, "syncdb.json").read_text())

        self.assertEqual("DIFF CONTENTS", Path(dst, "subdir/0.txt").read_text())

        # Test behaviour when syncing into a non-empty destination with an empty journal.
        os.unlink(Path(src, "syncdb.json"))
        os.utime(Path(file_src, "subdir/0.txt"), times=(0, 3))
        os.utime(Path(dst, "subdir/0.txt"), times=(0, 0))
        result = run(file_src, dst, '--size-only', '--no-inode', '--sync-db', Path(src, "syncdb.json"))
        print(Path(src, "syncdb.json").read_text())
        self.check_files(file_src, srcs, dst, check_mtimes=False)
        self.assertEqual(0, Path(dst, "subdir/0.txt").stat().st_mtime,
                         "File should not have been copied when journal is new as size is same")
        
if __name__ == '__main__':
  unittest.main()
