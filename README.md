# gio-sync

This project uses the [Gio](https://docs.gtk.org/gio/) library and [GVfs](https://en.wikipedia.org/wiki/GVfs) to sync files between two locations.

File access for MTP devices such as Android phones are notoriously fickle on Linux, and I wrote this program because Gnome's file system turned out to be the only way that I could sync files to and from a particular MTP device. The various MTP Fuse filesystems weren't working; only Gnome Files was. This program is a way to make use of Gnome's IO libraries to sync files using the commandline.

You might also be interested in looking at this project for an example of how to use PyGObject to access Glib and GTK functions from Python.

# Things to know before you start

## No warranty!

Although I use this on my own files, I also have good backups. All care has of course been taken during development, but please be careful with your important files! Consider running with the `--dry-run` parameter first to be sure that this program will do what you expect it to do.

## The `--size-only` option: MTP has poor support for modification times

Some MTP devices record the file creation time, some don't. Some devices totally re-write the file when a new version of the file is pushed to the device, some don't. Some will update the 'timestamp' on the MTP file when this happens, and others won't.

I don't believe any MTP device will allow setting of modification times on the MTP device, so there's no way to make sure that modification times match on the source and destination. This makes syncing by timestamp obviously difficult.

If having a source modification timestamp greater than the time the file was last pushed to the device is sufficient to detect a change in your case, and if you're lucky enough to have a device that updates the timestamp when a file is pushed, and if the file is not otherwise modified on the device, then you shouldn't have too many problems making sure the latest version of a file makes it to your device. 

Copying from MTP to a proper filesystem is also usually problematic. For instance, having a text file on your phone that you update regularly. Many devices will never change the MTP timestamp as the file is changed. However, the size check should still catch many of these issues.

For any other unusual cases, the `--size-only` option might help.

If one-way syncing from a source with good metadata support is good enough for your case, then another alternative 
that also executes much faster is the `--sync-db` option. See the RUNNING section below.

## You must mount everything yourself, first

This program won't mount any filesystems for you. Please make sure you can see your devices in the Gnome file explorer before running the program.

## Only Linux is supported

If you have Windows, you probably don't need this program anyway.

## Many file attributes aren't synced

This is because of the focus on MTP, and because of MTP's general lack of support for setting file attributes.

## Symlinks

Symlinks aren't followed, except in the given source and dest paths.
Please see the program help for more information about symlink handling.

## If you need something, let me know

If you think this program could help you out in some way that it's not doing currently, then please raise a feature request in the [Bug Tracker](https://github.com/dlbeswick/gio-sync/issues) and let me know what your use case is. I'll see if I can help, or give you some pointers if you'd like to add the new functionality yourself.

# Installation

## From Github

Download the `.whl` file from the most recent release at the [Github Releases page](https://github.com/dlbeswick/gio-sync/issues). After this, install using PIP by running:

    pip install --upgrade <.whl file name>

## From source

1. Make sure the development package for `gobject-introspection` is installed on your system. On Ubuntu, type `sudo apt install libgirepository1.0-dev` in the Terminal. This is a requirement of the PyGObject PIP package.
1. Make sure you have Python 3, PIP and the PIP `build` package installed. You'll probably also need to install `python3-venv` as `build` seems to complain on Ubuntu without it, even if you have `virtualenv` installed separately via PIP.

        sudo apt install python3 python3-pip python3-venv python3-build

1. Build the package:

        python3 -m build
		 
1. Install the package with dependencies: 

        pipx install dist/*.whl

# Running

1. Make sure the various devices and file locations you're syncing between are mounted in GVfs; in other words, make sure you can see them in Gnome Files.
1. Open the source and destination location windows. Press CTRL+L and look at the location bar at the top of the window to get the GVfs URI for each location. These URIs would start with `mtp://` or `sftp://`, for example. For regular file locations, just add `file://` in front of the path, i.e. `file:///home/my_username/Music`
1. Supply the source and destination URIs to `gio-sync`. Make sure to use quotes around the paths if they contain spaces. Note that the destination path must always point to a directory, and that directory will be created if needed.

## Usage example

    gio-sync file:///home/user/Music "mtp:///MY_PHONE_ID_123345/SD Card/music_synced"
	
## "Ignore" files/exclusions

Any "ignored" file won't be synced to the destination.

Note that if a file or directory is ignored at the source, it is currently also ignored at the destination, meaning that ignored files that were previously synced will not be deleted or otherwise touched. You may need to manually clean up already-synced ignored destination files. Let me know if a change to this behaviour would be useful to you.

There are three options for ignoring files and excluding them from the sync.

### `--ignore` option

This option allows you to specify one or more `.gitignore` specifications directly, according to the format described [here](https://git-scm.com/docs/gitignore). 

Each ignored entry is concatenated into a single set of instructions in order, as if it had come from the lines of a single `.gitignore` file.

Example:

    gio-sync file:///home/user/Music "mtp:///MY_PHONE_ID_123345/SD Card/music_synced" --ignore '*.jpg' '*.png'

### `--ignore-file` option

This option allows you to specify a Gvfs URI (or plain file path) to one or more files that follow the `.gitignore` format. Example:

    gio-sync file:///home/user/Music "mtp:///MY_PHONE_ID_123345/SD Card/music_synced" --ignore-file ~/backup/ignore-list.txt ~/backup/ignore-list-2.txt

### `--gitignore` option

When given, this option will parse any `.gitignore` files found in any of the synced source directories and exclude the files that match the specifications inside. Similarly to how Git operates, `.gitignore` files at one directory level apply to all directories beneath it, too.

This option doesn't cover any other files such as `.git/info/exclude`. Please add those files via the `--ignore-file` option if you wish to use them, for now. Let me know if this option would be useful to you.

### Sync DB

When the `--sync-db` option is given, metadata from the source side is cached in a local db as files are synced. 
It's assumed that the destination side will never change except by this process, and so it's very quick to check which
destination files need updating when source files change. 

To get the benefit from this option, the source side should be quick to calculate metadata whereas the destination side
should not. In this case, a sync of tens of thousands of files having no changes can finish almost instantly.

The default options are usually the best choices, but this mode also respects options such as `--size-only` and 
`--checksum`. There's not really a need to use `--size-only` here, in most cases, as the MTP timestamp problem is
sidestepped by caching source system timestamps and assuming no changes on the destination side.

If syncing to a destination where files already exist, start with a blank db. If the two sides get out of sync for
some reason, then delete the db. In both cases, `gio-sync` will detect that the database is missing or incomplete and
will execute slow metadata queries until the db has been fully built again. Subsequent syncs will be fast.

It's safe to cancel the program while a sync with DB is happening. Again, on next run, the incomplete database will be
detected and the syncs will be slower until the db is fully rebuilt. The database writes to disk regularly and so should be consistent with the state of the destination, even after most varieties of interruption. This is more likely
when the destination provides "atomic" copy operations, as MTP does.

Use of `--checksum-on-copy` is extra-helpful when using this mode.

### `--checksum-on-copy` option

This option will read both source and destination files and calculate a checksum before every copy. If the checksums
match, the copy will be skipped. This can be helpful to avoid wearing out your SD card when fiddling with large files'
metadata.

### `--checksum` option

This is a stricter version of the above where if all other metadata is equal, then checksums are calculated for source and dest files, and not just on copy. If checksums differ, then the files are considered different. It can be a lot slower as a result, but can be handy if you're not sure if file contents have got out of sync somehow, or corrupted.

When used together with `--sync-db`, cached checksums from the destination will be used when available. However, source
checksums always need to be calculated, so the sync will still be slower than usual, even with a fully built DB.

This option also implies `--checksum-on-copy`.

# Further help

Please run `gio-sync --help` for further information and additional commandline parameters.

# FAQ

## Is this really necessary?

[Gvfs makes use of libmtp](https://gitlab.gnome.org/GNOME/gvfs/-/blob/master/daemon/gvfsbackendmtp.c) for its MTP backend, just the same as projects like `jmtpfs`. In theory it should work just as well, but in practice these two projects could make use of `libmtp` in such different ways that Gvfs could well perform much better than other projects for some devices. This was my experience. At least the user can know that if Gnome Files works for their device, then this sync tool will also work. This tool also worked for me even when using rsync across the Gvfs file system path in /var/run didn't work.

Because it uses simple MTP operations directly via Gio, it can be much quicker to run than other tools that are written assuming a regular POSIX filesystem.

The addition of the "sync db" option provides a less common function that can be very useful to speeding up one-way
syncs to services that are slow at querying metadata and walking file trees, like MTP.

# For developers

You can run tests as follows:

    python test/test.py
	
The tests are system-level tests that call the `gio-sync` command directly. As long as they're run from the root, then
the correct code should be executed during testing.

Run a specific test like so:

    python test/test.py Test.test_syncdb
    
See the Python `unittests` documentation for more information.
    
# Issues

Please do log any issues you come across in the [Bug Tracker](https://github.com/dlbeswick/gio-sync/issues).
