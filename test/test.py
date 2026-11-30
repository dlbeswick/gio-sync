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

import os
import subprocess
import tempfile
import unittest
from pathlib import Path, PurePath

def run(*args):
  args_final = ["gio-sync", "--verbose"] + list(args)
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


class Test(unittest.TestCase):

  def check_files(self, src_dir, srcs, dst_dir, expected_modtime_update, expected=None):
    """
    Check that files in the source and destination dir match.
    File existence, content and modification times are checked.
    
    :param expected: If given, then this list is used as the list of files expected in the destination.
                     Otherwise, the same list of source files is used.
    """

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
    
    if expected_modtime_update:
      for src, dst, _ in output_files:
        self.assertLessEqual(
          src.stat().st_mtime, dst.stat().st_mtime, f"File {dst} has unexpected mtime"
        )
        
      print("All file modification times are >= source.")
    else:
      for src, dst, _ in output_files:
        if src.stat().st_size != dst.stat().st_size:
          self.assertNotEqual(
            src.stat().st_mtime, dst.stat().st_mtime, f"File {dst} has unexpectedly equal mtime"
          )
        
      print("All file modification times are != source where size is not equal.")
    
  def run_and_check_files(self, src_dir, srcs, dst_dir, dsts, expected_modtime_update, expected_dsts=None, *postargs):
    make_test_files(src_dir, srcs, dst_dir, dsts)
    run(src_dir, dst_dir, *postargs)
    self.check_files(src_dir, srcs, dst_dir, expected_modtime_update, expected_dsts)

    
  def test_recurse(self):
    with tempfile.TemporaryDirectory() as src:
      test_input_files = [
        "0.txt",
        "1/1.txt",
        "1/2/2.txt",
        "1/2/3/3.txt"
      ]
      
      self.run_and_check_files(src, test_input_files, os.path.join(src, "out"), [], True)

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
          ],
          True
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
          
        self.check_files(src, srcs, dst, True)

        # Test size change without timestamp change
        with open(Path(src, "1/2/3/3change.txt"), "w") as io:
          io.write("new data in the file 2")

        os.utime(Path(src, "1/2/3/3change.txt"), ns=(0, 0))
        os.utime(Path(dst, "1/2/3/3change.txt"), ns=(0, 0))
        run(src, dst)

        self.check_files(src, srcs, dst, True)
        
        # Test mtime change detection
        print("MTIME CHANGE")
        os.utime(Path(src, "1/2/3/3change.txt"), ns=(1000, 0))
        os.utime(Path(dst, "1/2/3/3change.txt"), ns=(0, 0))

        run(src, dst)
        
        self.check_files(src, srcs, dst, True)
        
        # Test --size-only
        print("SIZE ONLY")
        os.utime(Path(src, "1/2/3/3change.txt"), ns=(1000, 0))
        os.utime(Path(dst, "1/2/3/3change.txt"), ns=(0, 0))

        run('--size-only', src, dst)
        
        self.assertEqual(Path(dst, "1/2/3/3change.txt").stat().st_mtime_ns, 0,
                         "Dest file should not have been copied as timestamp changes without size")
        
  def test_modtime(self):
    def setup(src, dst):
      srcs, dsts = make_test_files(
        src,
        [
          "size-same-modtime-same.txt",
          "size-diff-modtime-same.txt",
          "size-same-modtime-diff.txt",
          "size-diff-modtime-diff.txt",
          "extra.txt"
        ],
        dst,
        [
          "size-same-modtime-same.txt",
          "size-diff-modtime-same.txt",
          "size-same-modtime-diff.txt",
          "size-diff-modtime-diff.txt",
          "deleted.txt"
        ]
      )

      with open(Path(src, "size-diff-modtime-diff.txt"), "w") as io:
        io.write("new data in the file")
      with open(Path(src, "size-diff-modtime-same.txt"), "w") as io:
        io.write("new data in the file")

      os.utime(Path(src, "size-same-modtime-same.txt"), ns=(0, 0))
      os.utime(Path(src, "size-diff-modtime-same.txt"), ns=(0, 0))
      os.utime(Path(dst, "size-same-modtime-same.txt"), ns=(0, 0))
      os.utime(Path(dst, "size-diff-modtime-same.txt"), ns=(0, 0))

      os.utime(Path(src, "size-same-modtime-diff.txt"), ns=(1000, 0))
      os.utime(Path(src, "size-diff-modtime-diff.txt"), ns=(0, 0))
      os.utime(Path(dst, "size-same-modtime-diff.txt"), ns=(1000, 0))
      os.utime(Path(dst, "size-diff-modtime-diff.txt"), ns=(0, 0))

      return srcs

    expected = [
      "size-same-modtime-same.txt",
      "size-diff-modtime-same.txt",
      "size-same-modtime-diff.txt",
      "size-diff-modtime-diff.txt",
      "extra.txt"
    ]

    with tempfile.TemporaryDirectory() as src:
      with tempfile.TemporaryDirectory() as dst:
        srcs = setup(src, dst)
        run('--size-only', '--times', src, dst)
        self.check_files(src, srcs, dst, True, expected)

    with tempfile.TemporaryDirectory() as src:
      with tempfile.TemporaryDirectory() as dst:
        srcs = setup(src, dst)
        run('--size-only', '--no-times', src, dst)
        self.check_files(src, srcs, dst, False, expected)
        
  def test_single_file(self):
    with tempfile.TemporaryDirectory() as src:
      with tempfile.TemporaryDirectory() as dst:
        srcs, _ = make_test_files(src, ["0.txt"], dst, [])

        run(f"{src}/0.txt", dst)
          
        self.check_files(src, srcs, dst, True)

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
      
      self.run_and_check_files(src, test_input_files, os.path.join(src, "out"), [], True, ["0.txt"],
                               '--ignore', 'ignore*', 'exclude*')

  def test_ignore_file(self):
    with tempfile.TemporaryDirectory() as src:
      test_input_files = [
        (".gitignore", "/ignore*\n*exclude*"),
        "0.txt",
        "ignore_1.txt",
        "ignore_2.txt",
        "exclude_3.txt",
      ]
      
      self.run_and_check_files(src, test_input_files, os.path.join(src, "out"), [], True, ["0.txt", ".gitignore"],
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
      
      self.run_and_check_files(src, test_input_files, os.path.join(src, "out"), [], True, ["0.txt", ".gitignore"],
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
      
      self.run_and_check_files(src, test_input_files, os.path.join(src, "out"), [], True,
                               ["0.txt",
                                ".gitignore",
                                "don't_exclude_me.txt",
                                "child_with_gitignore/.gitignore",
                                "child_with_gitignore/child2/do_not_rootignore_me_i'm_not_root.txt"],
                               '--gitignore')
      
if __name__ == '__main__':
  unittest.main()
