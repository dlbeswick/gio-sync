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

def run(*args):
  args_final = ["python", "-m", "gio_sync.gio_sync", "--verbose"] + list(args)
  print("RUN ", args_final)
  result = subprocess.run(args_final, capture_output=True, universal_newlines=True)
  print("\n\nSTDOUT:\n" + result.stdout)
  print("\n\nSTDERR:\n" + result.stderr)
  return result

def make_test_files(src_dir, srcs, dst_dir, dsts):
  def make_dir_or_file(base, path_or_tuple):
    match path_or_tuple:
      case (path, contents):
        f = path
        contents_to_write = contents
      case single_path:
        f = single_path
        contents_to_write = None
    
    p = Path(base, f)
    if '.' in p.name:
      print("Make file", p)
      p.parent.mkdir(parents=True, exist_ok=True)
      if contents_to_write:
        print("  Contents:\n  @ ", '\n  @ '.join(contents_to_write.split()))
        p.write_text(contents_to_write)
      else:
        p.touch()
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
      print(f"{os.path.join(dir,d)}/")
    for file in files:
      print(os.path.join(dir,file))
        

class Test(unittest.TestCase):

  def check_files(self, src_dir, srcs, dst_dir, expected=None):

    if expected == None:
      expected = srcs
    
    output_files = []
    for dir, dirs, files in os.walk(dst_dir):
      for file in files:
        relative = PurePath(dir, file).relative_to(dst_dir).as_posix()
        output_files.append((Path(src_dir, relative), Path(dst_dir, relative), relative))

    self.assertEqual(set(expected), {r for src, dst, r in output_files})
    print("All expected files are present.")

    for src, dst, _ in output_files:
      with open(src) as src_io:
        with open(dst) as dst_io:
          self.assertEqual(src_io.read(), dst_io.read(), f"File {dst} has content mismatch")
    print("All file content matches.")
    
    for src, dst, _ in output_files:
      # Note that Gio wasn't writing mod times with nanosecond precision for me, so just check up to
      # microseconds.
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
      
      self.run_and_check_files(src, test_input_files, os.path.join(src, "out"), [])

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
        run(src, dst)
          
        self.check_files(src, srcs, dst)

        # Test size change without timestamp change
        with open(Path(src, "1/2/3/3change.txt"), "w") as io:
          io.write("new data in the file 2")

        os.utime(Path(src, "1/2/3/3change.txt"), ns=(0, 0))
        os.utime(Path(dst, "1/2/3/3change.txt"), ns=(0, 0))
        run(src, dst)

        self.check_files(src, srcs, dst)
        
        # Test mtime change detection
        os.utime(Path(src, "1/2/3/3change.txt"), ns=(1, 0))
        os.utime(Path(dst, "1/2/3/3change.txt"), ns=(0, 0))

        run(src, dst)
        
        self.check_files(src, srcs, dst)
        
        # Test --size-only
        os.utime(Path(src, "1/2/3/3change.txt"), ns=(1, 0))
        os.utime(Path(dst, "1/2/3/3change.txt"), ns=(0, 0))

        run('--size-only', src, dst)
        
        self.assertEqual(Path(dst, "1/2/3/3change.txt").stat().st_mtime_ns, 0,
                         "Dest file should not have been copied as timestamp changes without size")
        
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

        result = run(f"{src}/delete.txt", dst)
        self.assertEqual(result.returncode, 1)
        self.assertIn(result.stdout, "No such file")
    
  def test_case_insensitive_protected(self):
    with tempfile.TemporaryDirectory() as src:
      with tempfile.TemporaryDirectory() as dst:
        srcs, _ = make_test_files(src, ["file0.txt", "File0.txt"], dst, ["file0.txt"])

        result = run("--case-insensitive-protect", src, dst)
        self.assertEqual(result.returncode, 1)
        self.assertIn(result.stdout, "differ only by case")

  def test_ignore(self):
    with tempfile.TemporaryDirectory() as src:
      test_input_files = [
        "0.txt",
        "ignore_1.txt",
        "ignore_2.txt",
        "exclude_3.txt",
      ]
      
      self.run_and_check_files(src, test_input_files, os.path.join(src, "out"), [], ["0.txt"], '--ignore', 'ignore*', 'exclude*')

  def test_ignore_file(self):
    with tempfile.TemporaryDirectory() as src:
      test_input_files = [
        (".gitignore", "/ignore*\n*exclude*"),
        "0.txt",
        "ignore_1.txt",
        "ignore_2.txt",
        "exclude_3.txt",
      ]
      
      self.run_and_check_files(src, test_input_files, os.path.join(src, "out"), [], ["0.txt", ".gitignore"],
                               '--ignore-file', os.path.join(src, ".gitignore"))
      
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
      
      self.run_and_check_files(src, test_input_files, os.path.join(src, "out"), [], ["0.txt", ".gitignore"],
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
      
      self.run_and_check_files(src, test_input_files, os.path.join(src, "out"), [],
                               ["0.txt",
                                ".gitignore",
                                "don't_exclude_me.txt",
                                "child_with_gitignore/.gitignore",
                                "child_with_gitignore/child2/do_not_rootignore_me_i'm_not_root.txt"],
                               '--gitignore')

  def test_syncdb(self):
    with tempfile.TemporaryDirectory() as src:
      with tempfile.TemporaryDirectory() as dst:
        file_src = os.path.join(src, "in")
        
        srcs, _ = self.run_and_check_files(
          file_src,
          [
            "subdir/0.txt"
          ],
          dst,
          [],
          None,
          '--sync-db', os.path.join(src, "syncdb.json")
        )

        with open(os.path.join(src, "syncdb.json")) as f:
          print(f.read())

        print("APPENDING JOURNAL")
        
        with open(os.path.join(src, "syncdb.json"), "a+") as f:
          extra_dst_files = [
            {
              "ctime": "1796453516",
              "ftype": "f",
              "inode": "20120",
              "mtime": "1796453516",
              "operation": "cu",
              "size": "0",
              "src_path": dst + "/subdir/extra.txt"
            },
            {
              "ctime": "1796453516",
              "ftype": "d",
              "inode": "20120",
              "mtime": "1796453516",
              "operation": "cu",
              "size": "0",
              "src_path": dst + "/subdir_extra"
            },
            {
              "ctime": "1796453516",
              "ftype": "f",
              "inode": "20120",
              "mtime": "1796453516",
              "operation": "cu",
              "size": "0",
              "src_path": dst + "/subdir_extra/extra.txt"
            }
          ]

          for r in extra_dst_files:
            json.dump(r, f)
            if r["ftype"] == 'd':
              print(f"MAKE DIR {r['src_path']}")
              os.mkdir(r["src_path"])
            else:
              print(f"MAKE FILE {r['src_path']}")
              with open(r["src_path"], 'w') as _:
                pass
            f.write("\n")

        print_tree(dst)
            
        with open(os.path.join(src, "syncdb.json")) as f:
          print(f.read())
            
        run(file_src, dst, '--sync-db', os.path.join(src, "syncdb.json"))
        self.check_files(file_src, srcs, dst)
          
        with open(os.path.join(src, "syncdb.json")) as f:
          print(f.read())
          
if __name__ == '__main__':
  unittest.main()
