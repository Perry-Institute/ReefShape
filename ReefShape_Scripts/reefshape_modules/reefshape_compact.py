"""
Compact Project: shrink a ReefShape project for long-term storage.

For each selected timepoint (chunk) it can:
  * remove key points, depth maps, and the orthophotos behind every
    orthomosaic (the orthomosaics themselves stay);
  * replace every DEM finer than a threshold (2 mm by default) with a copy
    at the threshold resolution, then delete the fine one;
  * delete folders in <project>.files that nothing references any more:
    leftovers from interrupted builds and superseded data.

Metashape deletes an asset's folder from disk when the project is saved
after the asset is removed. It does so even when another chunk still uses
the files: a chunk made with Duplicate Chunk points at the original's DEM
tiles instead of copying them, and removing the original's DEM then breaks
the copy's (tested in Metashape 2.3). So before anything is removed, the
project's manifests are read (project_files.ProjectIndex) and anything
another timepoint depends on is kept unless that timepoint is giving it up in
the same run. What was kept, and why, is reported.

A DEM is downsampled with Metashape's Transform DEM (Chunk.transformRaster),
resampling the existing DEM into a new one inside the project, rather than
rebuilding it: that keeps exactly the surface that is there, needs neither the
mesh nor the point cloud it was built from, and keeps the extent and
projection. The copy is then checked against the original by sampling heights;
if they disagree the copy is discarded and the original kept, so a DEM can
never be silently replaced by a wrong one.
"""

import os
import statistics

import Metashape

from reefshape_modules import project_files
from reefshape_modules.reefshape_core import (COMPLETED, Reporter, WorkflowError,
                                              WorkflowResult)
from reefshape_modules.project_files import human

COMPACT_DEM_RESOLUTION = 0.002
NODATA = -32767.0
# A downsampled DEM must agree with the original to within this, as the median
# over a grid of sample points. Downsampling moves individual heights by
# millimetres; a datum or unit mistake moves them by metres.
DEM_CHECK_TOLERANCE_M = 0.02
DEM_CHECK_GRID = 7
# Transform DEM keeps the extent and fits a whole number of pixels into it, so
# a "2 mm" result is really 2.0003 mm or 1.9997 mm. Anything within 1% of the
# threshold counts as already there, so a second run never resamples it again.
_RESOLUTION_SLACK = 0.01


def _fine(resolution, threshold):
    return resolution is not None and resolution < threshold * (1 - _RESOLUTION_SLACK)


def _elevation(chunk, key):
    return next((e for e in chunk.elevations if e.key == key), None)


def _depth_maps(chunk, key):
    return next((d for d in (getattr(chunk, "depth_maps_sets", None) or []) if d.key == key), None)


# --------------------------------------------------------------------------
# What there is to remove
# --------------------------------------------------------------------------

class ChunkSummary:
    """What one timepoint holds that Compact Project could remove, with sizes."""

    def __init__(self, chunk):
        self.key = chunk.key
        self.label = chunk.label
        self.keypoints = 0                 # bytes
        self.depth_maps = []               # [(key, bytes)]
        self.orthophotos = []              # [(orthomosaic key, bytes)]
        self.dems = []                     # [(key, resolution, bytes, {keys of chunks sharing its data})]
        self.unreferenced = []             # [(path, bytes, description)]

    def fine_dems(self, threshold):
        return [d for d in self.dems if _fine(d[1], threshold)]

    def estimate(self, keypoints=True, depth_maps=True, orthophotos=True,
                 downsample=True, threshold=COMPACT_DEM_RESOLUTION, unreferenced=True,
                 selected=None):
        """Rough bytes freed. A DEM at resolution r resampled to t keeps about
        (r/t)^2 of its size. A DEM whose data other timepoints share only
        counts when they are all in `selected` (otherwise it is kept)."""
        total = 0
        if keypoints:
            total += self.keypoints
        if depth_maps:
            total += sum(b for _k, b in self.depth_maps)
        if orthophotos:
            total += sum(b for _k, b in self.orthophotos)
        if downsample:
            total += sum(int(b * (1 - (r / threshold) ** 2))
                         for _k, r, b, shared in self.fine_dems(threshold)
                         if selected is None or shared <= set(selected))
        if unreferenced:
            total += sum(b for _p, b, _d in self.unreferenced)
        return total


class ProjectSummary:
    def __init__(self, doc, index):
        self.index = index
        self.chunks = {}
        self.project_unreferenced = []     # unreferenced folders outside any timepoint
        self.total_bytes = 0


def check_document(doc):
    """Raise WorkflowError if this project cannot be compacted."""
    if doc is None or not doc.path:
        raise WorkflowError(
            "Save the project first. Compact Project works on the project's "
            "files on disk, so it needs to have been saved at least once.")
    if not doc.path.lower().endswith(".psx"):
        raise WorkflowError("Compact Project works on .psx projects only (this is {}).".format(
            os.path.basename(doc.path)))
    if doc.read_only:
        raise WorkflowError(
            "This project is open read-only, so it cannot be changed. Reopen "
            "it with editing allowed (close any other copy of Metashape that "
            "has it open), then run Compact Project again.")


def summarise(doc):
    """Read the saved project from disk and list what each timepoint holds.

    Reflects the project as last saved. Raises project_files.ManifestError if
    the project's files cannot be read.
    """
    index = project_files.index_project(doc.path)
    summary = ProjectSummary(doc, index)
    summary.total_bytes = project_files.dir_size(index.files_dir) + project_files.file_size(doc.path)
    for chunk in doc.chunks:
        row = ChunkSummary(chunk)
        summary.chunks[chunk.key] = row
        for asset in index.assets_of(chunk.key):
            if asset.kind == "point_cloud":
                row.keypoints += sum(project_files.file_size(b) for b in asset.keypoint_blocks)
            elif asset.kind == "orthomosaic" and asset.image_blocks:
                row.orthophotos.append(
                    (asset.key, sum(project_files.file_size(b) for b in asset.image_blocks)))
            elif asset.kind == "depth_maps":
                row.depth_maps.append((asset.key, project_files.dir_size(asset.folder)))
            elif asset.kind == "elevation":
                elevation = _elevation(chunk, asset.key)
                if elevation is not None:
                    shared = {o[0] for o in index.owners_inside(folder=asset.folder)
                              if o[0] != chunk.key and o[0] is not None}
                    row.dems.append((asset.key, elevation.resolution,
                                     project_files.dir_size(asset.folder), shared))
    for path, chunk_key, size, description in index.unreferenced_dirs():
        if chunk_key in summary.chunks:
            summary.chunks[chunk_key].unreferenced.append((path, size, description))
        else:
            summary.project_unreferenced.append((path, size, description))
    return summary


# --------------------------------------------------------------------------
# Planning: never remove what another timepoint still uses
# --------------------------------------------------------------------------

class _Removal:
    def __init__(self, chunk_key, category, key, label, folder=None, files=None):
        self.chunk_key = chunk_key
        self.category = category    # keypoints, orthophotos, depth_maps, elevation
        self.key = key
        self.label = label
        self.folder = folder
        self.files = files or []

    @property
    def owner(self):
        return (self.chunk_key, self.category, self.key)


def _plan(doc, index, chunk_keys, keypoints, depth_maps, orthophotos, downsample, threshold):
    """(removals, warnings). Each removal is something Metashape will delete
    from disk on the next save; anything another timepoint depends on is
    dropped from the plan with a warning, unless that timepoint is giving it up
    too."""
    chunks = {c.key: c for c in doc.chunks}
    removals = []
    for chunk_key in chunk_keys:
        chunk = chunks[chunk_key]
        for asset in index.assets_of(chunk_key):
            if keypoints and asset.kind == "point_cloud" and asset.keypoint_blocks:
                removals.append(_Removal(chunk_key, "keypoints", asset.key,
                                         "key points", files=asset.keypoint_blocks))
            elif orthophotos and asset.kind == "orthomosaic" and asset.image_blocks:
                removals.append(_Removal(chunk_key, "orthophotos", asset.key,
                                         "orthophotos", files=asset.image_blocks))
            elif depth_maps and asset.kind == "depth_maps" and _depth_maps(chunk, asset.key) is not None:
                removals.append(_Removal(chunk_key, "depth_maps", asset.key,
                                         "depth maps", folder=asset.folder))
            elif downsample and asset.kind == "elevation":
                elevation = _elevation(chunk, asset.key)
                if elevation is not None and _fine(elevation.resolution, threshold):
                    removals.append(_Removal(
                        chunk_key, "elevation", asset.key,
                        "{:.2f} mm DEM".format(elevation.resolution * 1000),
                        folder=asset.folder))

    warnings = []
    labels = {c.key: c.label for c in doc.chunks}
    while True:
        planned = {r.owner for r in removals}
        blocked = []
        for removal in removals:
            users = index.owners_inside(folder=removal.folder, files=removal.files)
            # The removal's own references, and the containing chunk's and
            # frame's manifests (which Metashape rewrites on save), are fine.
            others = {o for o in users
                      if o != removal.owner
                      and not (o[0] == removal.chunk_key and o[1] in ("frame", "chunk"))}
            if others - planned:
                blocked.append((removal, others - planned))
        if not blocked:
            break
        for removal, users in blocked:
            removals.remove(removal)
            names = sorted({labels.get(o[0], str(o[0])) for o in users})
            hint = (" Select {} as well to compact both.".format(", ".join(names))
                    if all(o[0] not in chunk_keys for o in users) else "")
            warnings.append(
                "{}: kept the {}, because {} still use{} its data (they were "
                "made by duplicating this chunk).{}".format(
                    labels.get(removal.chunk_key, removal.chunk_key), removal.label,
                    ", ".join(names), "s" if len(names) == 1 else "", hint))
    return removals, warnings


# --------------------------------------------------------------------------
# DEM downsampling
# --------------------------------------------------------------------------

def _sample_heights(elevation, grid=DEM_CHECK_GRID):
    """Heights on a grid across the DEM's extent; None where there is no data."""
    heights = []
    for i in range(grid):
        for j in range(grid):
            x = elevation.left + (elevation.right - elevation.left) * (i + 0.5) / grid
            y = elevation.bottom + (elevation.top - elevation.bottom) * (j + 0.5) / grid
            try:
                z = elevation.altitude(Metashape.Vector([x, y]))
            except Exception:
                z = None
            heights.append(None if z is None or z <= NODATA + 1 or abs(z) > 1e20 else z)
    return heights


def _same_surface(old, new):
    """(agrees, detail): whether the downsampled DEM matches the original."""
    pairs = [(a, b) for a, b in zip(_sample_heights(old), _sample_heights(new))
             if a is not None and b is not None]
    if len(pairs) >= 5:
        median = statistics.median(abs(a - b) for a, b in pairs)
        return median <= DEM_CHECK_TOLERANCE_M, "median height difference {:.3f} m over {} points".format(
            median, len(pairs))
    # Too little overlap to sample (a very sparse DEM): fall back to the range.
    try:
        spread = max(abs(old.min - new.min), abs(old.max - new.max))
    except Exception:
        return False, "could not compare heights"
    return spread <= 0.5, "height range differs by {:.3f} m".format(spread)


def _downsample_dem(chunk, elevation, threshold, reporter):
    """Add a copy of `elevation` resampled to `threshold` resolution with
    Transform DEM. Returns the new Elevation, or raises WorkflowError if the
    copy does not match the original."""
    before = {e.key for e in chunk.elevations}
    kwargs = dict(source_data=Metashape.ElevationData, asset=elevation.key,
                  resolution=threshold, nodata_value=NODATA,
                  # The default clips to the boundary shapes, which would also
                  # shrink the DEM; keep its full extent.
                  clip_to_boundary=False, replace_asset=False,
                  progress=reporter.progress_callback())
    if elevation.projection is not None:
        kwargs["projection"] = elevation.projection
    chunk.transformRaster(**kwargs)
    added = [e for e in chunk.elevations if e.key not in before]
    if not added:
        raise WorkflowError("Transform DEM did not produce a new DEM")
    new = added[0]
    agrees, detail = _same_surface(elevation, new)
    if not agrees:
        chunk.remove(new)
        raise WorkflowError("the downsampled copy did not match the original ({})".format(detail))
    try:
        new.label = elevation.label or ""
        existing = set(new.meta.keys())
        for key, value in elevation.meta.items():
            if key not in existing:
                new.meta[key] = value       # keep the original build notes
        new.meta["ReefShape/DownsampledFrom"] = "{:.6f}".format(elevation.resolution)
    except Exception:
        pass   # labels and build notes are nice to keep, not essential
    return new


# --------------------------------------------------------------------------
# The whole operation
# --------------------------------------------------------------------------

def compact_project(doc, chunk_keys, keypoints=True, depth_maps=True, orthophotos=True,
                    downsample_dems=True, dem_resolution=COMPACT_DEM_RESOLUTION,
                    unreferenced=True, project_unreferenced=False, reporter=None):
    """Compact the selected timepoints of the open project, then save it.

    Returns a WorkflowResult whose `freed` attribute holds the bytes freed on
    disk and whose warnings explain anything that was kept.
    """
    reporter = reporter or Reporter()
    check_document(doc)
    chunk_keys = [k for k in chunk_keys]
    if not chunk_keys:
        raise WorkflowError("Select at least one timepoint to compact.")
    if not (keypoints or depth_maps or orthophotos or downsample_dems
            or unreferenced or project_unreferenced):
        raise WorkflowError("Select at least one thing to remove.")
    if downsample_dems and not dem_resolution > 0:
        raise WorkflowError("The DEM resolution must be greater than zero.")
    chunks = {c.key: c for c in doc.chunks}
    missing = [k for k in chunk_keys if k not in chunks]
    if missing:
        raise WorkflowError("These timepoints are no longer in the project: {}".format(missing))

    warnings = []
    total = 6

    reporter.step("Saving the project", 1, total)
    doc.save()
    reporter.step("Reading the project's files", 2, total)
    try:
        index = project_files.index_project(doc.path)
    except project_files.ManifestError as exc:
        raise WorkflowError("Could not read this project's files, so nothing was changed:\n{}".format(exc))
    size_before = project_files.dir_size(index.files_dir) + project_files.file_size(doc.path)

    removals, plan_warnings = _plan(doc, index, chunk_keys, keypoints, depth_maps,
                                    orthophotos, downsample_dems, dem_resolution)
    warnings.extend(plan_warnings)

    # DEM replacements first, while every original is still on disk (a
    # duplicated chunk's DEM reads another chunk's tiles).
    dems = [r for r in removals if r.category == "elevation"]
    replaced = {}
    for n, removal in enumerate(dems, 1):
        chunk = chunks[removal.chunk_key]
        elevation = _elevation(chunk, removal.key)
        reporter.step("{}: {} to {:g} mm ({} of {})".format(
            chunk.label, removal.label, dem_resolution * 1000, n, len(dems)), 3, total)
        active = chunk.elevation.key if chunk.elevation is not None else None
        try:
            replaced[removal.owner] = (_downsample_dem(chunk, elevation, dem_resolution,
                                                       reporter), active)
        except WorkflowError as exc:
            warnings.append("{}: kept the {}, because {}.".format(chunk.label, removal.label, exc))
            removals.remove(removal)
        finally:
            # Transform DEM may make its result the active DEM; put the
            # original back until the swap below.
            restore = _elevation(chunk, active) if active is not None else None
            if restore is not None:
                chunk.elevation = restore

    reporter.step("Removing key points, depth maps, orthophotos and fine DEMs", 4, total)
    done = []
    for removal in removals:
        chunk = chunks[removal.chunk_key]
        if removal.category == "keypoints":
            chunk.tie_points.removeKeypoints()
        elif removal.category == "orthophotos":
            ortho = next((o for o in chunk.orthomosaics if o.key == removal.key), None)
            if ortho is None:
                continue
            ortho.removeOrthophotos()
        elif removal.category == "depth_maps":
            chunk.remove(_depth_maps(chunk, removal.key))
        elif removal.category == "elevation":
            new, active = replaced[removal.owner]
            chunk.remove(_elevation(chunk, removal.key))
            if active == removal.key:
                chunk.elevation = new
        done.append("{}: {}".format(chunk.label, removal.label
                                    if removal.category != "elevation"
                                    else "{} replaced with {:g} mm".format(removal.label, dem_resolution * 1000)))
        reporter.info("Removed " + done[-1])

    reporter.step("Saving the project", 5, total)
    doc.save()

    try:
        reporter.step("Deleting unreferenced files", 6, total)
    except Exception:
        # A cancel arriving now is too late to mean "nothing was saved": the
        # removals above are already saved. Deleting the leftovers is quick,
        # so finish rather than leave a half-reported state.
        pass
    deleted = []
    if unreferenced or project_unreferenced:
        try:
            index = project_files.index_project(doc.path)
            candidates = index.unreferenced_dirs()
        except project_files.ManifestError as exc:
            candidates = []
            warnings.append("Unreferenced files were left alone, because the project's "
                            "files could not be read after saving: {}".format(exc))
        for path, chunk_key, size, description in candidates:
            if chunk_key is None:
                wanted = project_unreferenced
            else:
                wanted = unreferenced and chunk_key in chunk_keys
            if not wanted:
                continue
            if project_files.remove_tree(path):
                deleted.append((path, size, description))
                reporter.info("Deleted {} ({}, {})".format(
                    os.path.relpath(path, index.files_dir), human(size), description))
            else:
                warnings.append("Could not fully delete {}.".format(path))

    size_after = project_files.dir_size(index.files_dir) + project_files.file_size(doc.path)
    result = WorkflowResult(COMPLETED, warnings)
    result.freed = max(0, size_before - size_after)
    result.size_before = size_before
    result.size_after = size_after
    result.removed = done
    result.deleted = deleted
    return result
