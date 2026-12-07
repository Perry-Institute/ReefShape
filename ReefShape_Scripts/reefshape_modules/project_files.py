"""
What a Metashape project holds on disk, read from its own manifests.

Metashape keeps a project's data in <project>.files/ as a tree of manifests:

    <project>.files/project.zip      names the chunk folders
      <chunk>/chunk.zip              names the frame folders
        <frame>/frame.zip            names the assets (DEMs, orthomosaics, ...)
          <asset>/<asset>.zip        names the asset's files (tiles, blocks)

This module reads every one of those, down to the asset level, and records
every file they reference. From that it answers two questions for Compact
Project: how big each removable thing is (key points, depth maps, orthophotos,
DEMs), and which folders nothing references any more, so Metashape can never
load them again and removing them cannot change the project.

The disk-side approach is adapted from pims-tools/MetashapeCleanup, with one
important difference. That tool ignores references starting with "../" on the
assumption that they point at source photos outside the project. But a chunk
made with Duplicate Chunk does not copy its DEM tiles: its DEM manifest
points at the original chunk's tiles with paths like
"../../../0/0/elevation.1/tile-0-0.tif". Ignoring those would let the
original's DEM folder look unreferenced once the original stops using it,
and deleting it would break the copy. Here every reference is resolved, and
any that lands inside the project counts, whichever chunk it comes from.

Safety rules:
  * Only directories at the chunk, frame and asset levels are ever removed,
    never loose files and never anything inside a live asset.
  * A directory is kept if any manifest anywhere references a file inside it.
  * If any manifest cannot be read, ManifestError is raised and the caller
    removes nothing.

Standard library only, so it can be tested outside Metashape.
"""

import os
import shutil
import stat
import zipfile
import xml.etree.ElementTree as ET


class ManifestError(Exception):
    """A project manifest is missing or unreadable; nothing should be removed."""


# --------------------------------------------------------------------------
# Small helpers
# --------------------------------------------------------------------------

def human(nbytes):
    """Format a byte count for display."""
    size = float(nbytes or 0)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if size < 1024.0 or unit == "TB":
            return "%d B" % size if unit == "B" else "%.1f %s" % (size, unit)
        size /= 1024.0


def _key(path):
    """Comparable form of a path: absolute, normalised, case-folded on Windows."""
    return os.path.normcase(os.path.normpath(os.path.abspath(path)))


def file_size(path):
    try:
        return os.path.getsize(path)
    except OSError:
        return 0


def dir_size(path):
    """Bytes under path, ignoring symlinks and unreadable entries."""
    total = 0
    for root, dirnames, filenames in os.walk(path, onerror=lambda e: None):
        dirnames[:] = [d for d in dirnames if not os.path.islink(os.path.join(root, d))]
        for name in filenames:
            full = os.path.join(root, name)
            if not os.path.islink(full):
                total += file_size(full)
    return total


def _long_path(path):
    """Windows refuses paths over 260 characters without the \\\\?\\ prefix."""
    if os.name == "nt":
        absolute = os.path.abspath(path)
        if not absolute.startswith("\\\\?\\"):
            return "\\\\?\\" + absolute
    return path


def _force_writable(root):
    """Make a tree removable (owner write, plus execute on directories)."""
    for dirpath, dirnames, filenames in os.walk(root, onerror=lambda e: None):
        for target in [dirpath] + [os.path.join(dirpath, d) for d in dirnames]:
            try:
                os.chmod(target, os.stat(target).st_mode | stat.S_IWUSR | stat.S_IXUSR)
            except OSError:
                pass
        for name in filenames:
            target = os.path.join(dirpath, name)
            try:
                os.chmod(target, os.stat(target).st_mode | stat.S_IWUSR)
            except OSError:
                pass


def remove_tree(path):
    """Delete a directory tree; returns whether it is gone."""
    if not os.path.exists(path):
        return True
    shutil.rmtree(_long_path(path), ignore_errors=True)
    if not os.path.exists(path):
        return True
    _force_writable(path)
    shutil.rmtree(_long_path(path), ignore_errors=True)
    return not os.path.exists(path)


def describe(name):
    """What an unreferenced folder probably held, from its name. Display only."""
    base = name.split(".")[0]
    if name.endswith(".tmp") or ".tmp." in name:
        return "interrupted build scratch data"
    return {
        "depth_maps": "unreferenced depth maps",
        "model": "superseded mesh",
        "elevation": "superseded DEM",
        "point_cloud": "superseded point cloud",
        "orthomosaic": "superseded orthomosaic",
        "tiled_model": "superseded tiled model",
        "align": "stale alignment cache",
        "thumbnails": "unreferenced thumbnails",
        "shapes": "unreferenced shapes",
    }.get(base, "unreferenced data")


# --------------------------------------------------------------------------
# Manifests
# --------------------------------------------------------------------------

def _read_xml(zip_path, with_members=False):
    """Root element of the XML manifest inside zip_path, or None for a data
    block (a zip with no XML, such as images0.zip or points0.zip). With
    with_members, also the set of entry names inside the zip: an asset
    manifest can name its own entries (point_cloud.zip lists tracks.ply),
    which are not files on disk."""
    try:
        with zipfile.ZipFile(zip_path) as archive:
            names = archive.namelist()
            name = "doc.xml" if "doc.xml" in names else next(
                (n for n in names if n.endswith(".xml")), None)
            if name is None:
                root = None
            else:
                with archive.open(name) as stream:
                    root = ET.parse(stream).getroot()
    except (zipfile.BadZipFile, ET.ParseError, OSError) as exc:
        raise ManifestError("cannot read %s: %s" % (zip_path, exc))
    return (root, set(names)) if with_members else root


def _raw_refs(element):
    """Every path an element tree mentions: path="..." attributes, and the text
    of <path> and <mask> elements (which is how raster tiles are listed)."""
    for elem in element.iter():
        value = elem.get("path")
        if value:
            yield value
        if elem.tag in ("path", "mask") and elem.text and elem.text.strip():
            yield elem.text.strip()


def _resolve(base_dir, ref, files_key):
    """The comparable absolute path of ref, or None when it points outside the
    project's .files folder (source photos, for instance)."""
    ref = ref.replace("\\", "/")
    full = ref if os.path.isabs(ref) else os.path.join(base_dir, ref)
    key = _key(full)
    if key == files_key or key.startswith(files_key + os.sep):
        return key
    return None


class Asset:
    """One asset listed in a frame manifest (a DEM, an orthomosaic, ...)."""

    def __init__(self, chunk_key, kind, key, folder, manifest):
        self.chunk_key = chunk_key
        self.kind = kind            # tag name: elevation, orthomosaic, depth_maps, point_cloud, model ...
        self.key = key              # the id Metashape gives it (Elevation.key etc.), or None
        self.folder = folder        # real path of the asset's folder
        self.manifest = manifest    # real path of the asset's own manifest zip
        self.keypoint_blocks = []   # point_cloud only: key point data files
        self.image_blocks = []      # orthomosaic only: orthophoto data files

    def __repr__(self):
        return "Asset(%s, %s, %s)" % (self.chunk_key, self.kind, self.key)


class ProjectIndex:
    """Everything the manifests of one project reference.

    chunks:      {chunk key: chunk folder}
    assets:      [Asset]
    referenced:  {comparable file path: set of owners}, where an owner is
                 (chunk key, category, asset key) and category is the asset
                 kind, except that orthophoto blocks are "orthophotos" and key
                 point blocks are "keypoints" -- the parts Compact Project
                 removes separately from the asset that holds them.
    """

    def __init__(self, psx_path):
        self.psx = os.path.abspath(psx_path)
        self.files_dir = self.psx[:-4] + ".files"
        self.files_key = _key(self.files_dir)
        self.chunks = {}
        self.chunk_dirs = {}        # comparable chunk folder -> chunk key
        self.assets = []
        self.referenced = {}
        self._ancestors = None

    # -- building --

    def _add(self, path_key, owner):
        self.referenced.setdefault(path_key, set()).add(owner)
        self._ancestors = None

    def _refs_of(self, element, base_dir, owner):
        for ref in _raw_refs(element):
            key = _resolve(base_dir, ref, self.files_key)
            if key is not None:
                self._add(key, owner)

    def build(self):
        if not os.path.isfile(self.psx):
            raise ManifestError("no such project: %s" % self.psx)
        project_zip = os.path.join(self.files_dir, "project.zip")
        if not os.path.isfile(project_zip):
            raise ManifestError("missing manifest %s" % project_zip)
        root = _read_xml(project_zip)
        if root is None:
            raise ManifestError("no XML manifest in %s" % project_zip)
        self._add(_key(project_zip), (None, "project", None))

        for chunk_elem in root.iter("chunk"):
            path = chunk_elem.get("path")
            if not path:
                continue
            try:
                chunk_key = int(chunk_elem.get("id"))
            except (TypeError, ValueError):
                chunk_key = chunk_elem.get("id")
            chunk_zip = os.path.join(self.files_dir, path)
            self._add(_key(chunk_zip), (chunk_key, "chunk", None))
            if not os.path.isfile(chunk_zip):
                raise ManifestError("missing manifest %s" % chunk_zip)
            chunk_dir = os.path.dirname(chunk_zip)
            self.chunks[chunk_key] = chunk_dir
            self.chunk_dirs[_key(chunk_dir)] = chunk_key
            self._read_chunk(chunk_key, chunk_zip)
        return self

    def _read_chunk(self, chunk_key, chunk_zip):
        root = _read_xml(chunk_zip)
        if root is None:
            raise ManifestError("no XML manifest in %s" % chunk_zip)
        chunk_dir = os.path.dirname(chunk_zip)
        owner = (chunk_key, "chunk", None)
        self._refs_of(root, chunk_dir, owner)
        frames = root.find("frames")
        for frame_elem in (frames.iter("frame") if frames is not None else []):
            path = frame_elem.get("path")
            if not path:
                continue
            frame_zip = os.path.join(chunk_dir, path)
            if not os.path.isfile(frame_zip):
                raise ManifestError("missing manifest %s" % frame_zip)
            self._read_frame(chunk_key, frame_zip)

    def _read_frame(self, chunk_key, frame_zip):
        root = _read_xml(frame_zip)
        if root is None:
            raise ManifestError("no XML manifest in %s" % frame_zip)
        frame_dir = os.path.dirname(frame_zip)
        # The frame's own references: cameras' photos (outside .files, so
        # dropped), and each asset's manifest.
        self._refs_of(root, frame_dir, (chunk_key, "frame", None))
        for elem in root.iter():
            path = elem.get("path")
            if not path or elem.tag in ("photo", "mask", "path"):
                continue
            if not path.lower().endswith(".zip"):
                continue
            manifest = os.path.join(frame_dir, path)
            try:
                key = int(elem.get("id")) if elem.get("id") is not None else None
            except ValueError:
                key = elem.get("id")
            asset = Asset(chunk_key, elem.tag, key, os.path.dirname(manifest), manifest)
            self.assets.append(asset)
            if os.path.isfile(manifest):
                self._read_asset(asset)

    def _read_asset(self, asset):
        root, members = _read_xml(asset.manifest, with_members=True)
        if root is None:
            return
        base = os.path.dirname(asset.manifest)
        inside = {m.replace("\\", "/") for m in members}

        def external(refs):
            return (r for r in refs if r.replace("\\", "/") not in inside)

        owner = (asset.chunk_key, asset.kind, asset.key)
        special = {}
        if asset.kind == "point_cloud":
            for kp in root.iter("keypoints"):
                special[kp] = "keypoints"
        elif asset.kind == "orthomosaic":
            for images in root.iter("images"):
                special[images] = "orthophotos"
        claimed = set()
        for parent, category in special.items():
            for ref in external(_raw_refs(parent)):
                key = _resolve(base, ref, self.files_key)
                if key is None:
                    continue
                claimed.add(key)
                self._add(key, (asset.chunk_key, category, asset.key))
                full = os.path.join(base, ref)
                (asset.keypoint_blocks if category == "keypoints"
                 else asset.image_blocks).append(full)
        for ref in external(_raw_refs(root)):
            key = _resolve(base, ref, self.files_key)
            if key is not None and key not in claimed:
                self._add(key, owner)

    # -- queries --

    def ancestors(self):
        """Every folder that holds a referenced file (comparable paths)."""
        if self._ancestors is None:
            found = set()
            for path in self.referenced:
                parent = os.path.dirname(path)
                while parent.startswith(self.files_key) and parent not in found:
                    found.add(parent)
                    parent = os.path.dirname(parent)
            self._ancestors = found
        return self._ancestors

    def chunk_of(self, path):
        """The chunk key a path lies under, or None for project-level paths."""
        key = _key(path)
        rel = os.path.relpath(key, self.files_key)
        top = rel.split(os.sep)[0]
        return self.chunk_dirs.get(os.path.join(self.files_key, top))

    def unreferenced_dirs(self):
        """[(path, chunk key or None, bytes, description)] for folders at the
        chunk, frame or asset level that nothing references."""
        live = self.ancestors()
        found = []

        def scan(directory, depth):
            try:
                entries = sorted(os.listdir(directory))
            except OSError as exc:
                raise ManifestError("cannot list %s: %s" % (directory, exc))
            for entry in entries:
                full = os.path.join(directory, entry)
                if not os.path.isdir(full) or os.path.islink(full):
                    continue
                if _key(full) in live:
                    if depth < 3:
                        scan(full, depth + 1)
                    continue
                found.append((full, self.chunk_of(full), dir_size(full), describe(entry)))

        scan(self.files_dir, 1)
        return found

    def assets_of(self, chunk_key, kind=None):
        return [a for a in self.assets
                if a.chunk_key == chunk_key and (kind is None or a.kind == kind)]

    def owners_inside(self, folder=None, files=None):
        """Owners of every reference to a file inside `folder`, or to one of
        `files`. Used to find who else depends on something before it goes."""
        owners = set()
        if folder is not None:
            prefix = _key(folder) + os.sep
            for path, who in self.referenced.items():
                if path.startswith(prefix):
                    owners |= who
        for path in files or ():
            owners |= self.referenced.get(_key(path), set())
        return owners


def index_project(psx_path):
    """Read every manifest of a saved project. Raises ManifestError."""
    return ProjectIndex(psx_path).build()
