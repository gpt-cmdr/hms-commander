"""Private shared GIS helpers for TauDEM/HMS workflows."""

from __future__ import annotations

import json
import math
import warnings
from pathlib import Path
from typing import Any, Dict, Mapping, Optional, Union


def json_default(value: Any) -> Any:
    """Serialize pathlib and CRS-like values inside JSON payloads."""

    if isinstance(value, Path):
        return str(value)
    return str(value)


def write_json(path: Union[str, Path], payload: Mapping[str, Any]) -> Dict[str, Any]:
    """Write JSON with stable formatting."""

    path = Path(path)
    existed = path.exists()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, indent=2, default=json_default) + "\n", encoding="utf-8")
    return {"status": "updated" if existed else "created", "bytes": path.stat().st_size}


def write_vector(path: Union[str, Path], gdf) -> Dict[str, Any]:
    """Write a vector dataset with stable overwrite behavior."""

    path = Path(path)
    suffix = path.suffix.lower()
    driver_by_suffix = {
        ".geojson": "GeoJSON",
        ".json": "GeoJSON",
        ".shp": "ESRI Shapefile",
        ".gpkg": "GPKG",
    }
    if suffix not in driver_by_suffix:
        raise ValueError(f"Unsupported vector output format for {path}")

    # GDAL can lose a datum shift, and in GeoJSON a CRS without a code.
    crs = gdf.crs
    if crs is not None:
        shifted = any(part.is_bound for part in (crs, *crs.sub_crs_list))
        if shifted or (suffix in (".geojson", ".json") and crs.to_epsg() is None):
            gdf = reproject(gdf, "EPSG:4326", follow_edges=False)

    existed = path.exists()
    path.parent.mkdir(parents=True, exist_ok=True)
    if suffix == ".shp":
        for sidecar_suffix in (".shp", ".shx", ".dbf", ".prj", ".cpg", ".qpj"):
            sidecar = path.with_suffix(sidecar_suffix)
            if sidecar.exists():
                sidecar.unlink()
    elif path.exists():
        path.unlink()

    gdf.to_file(path, driver=driver_by_suffix[suffix])
    return {"status": "updated" if existed else "created", "bytes": path.stat().st_size}


def is_located(crs) -> bool:
    """Tell whether a CRS gives positions on the earth. A local one only gives a unit."""

    return crs is not None and (crs.is_projected or crs.is_geographic)


def resolve_crs(crs_value: Any, fallback_crs: Optional[Any] = None):
    """Resolve a CRS-like value, using a supplied CRS only if it is missing, unreadable or local."""

    from pyproj import CRS

    if crs_value is None:
        return CRS.from_user_input(fallback_crs) if fallback_crs is not None else None
    try:
        resolved = CRS.from_user_input(crs_value)
    except Exception:
        return CRS.from_user_input(fallback_crs) if fallback_crs is not None else None

    if fallback_crs is not None and not is_located(resolved):
        return CRS.from_user_input(fallback_crs)
    return resolved


def _has_positions(gdf) -> bool:
    """Tell whether x and y are finite everywhere, and at most 400 (degrees or grads) if the CRS is geographic."""

    import numpy as np
    import shapely

    largest = 400.0 if gdf.crs.is_geographic else np.finfo(float).max
    return bool((np.abs(shapely.get_coordinates(gdf.geometry.to_numpy())) <= largest).all())


def attach_crs(gdf, resolved_crs, path: Path):
    """Attach the result of ``resolve_crs``, or refuse a unit or coordinates that this CRS cannot have.

    It differs from the CRS that the file has only if that is missing or local.
    """

    own, used = (crs.axis_info[0] for crs in (gdf.crs or resolved_crs, resolved_crs))
    ratio = own.unit_conversion_factor / (used.unit_conversion_factor or 1.0)
    if ratio and abs(ratio - 1) > 1e-5:
        raise ValueError(f"{path} is in {own.unit_name}. {resolved_crs.name} is in {used.unit_name}: not its CRS.")
    gdf = gdf.set_crs(resolved_crs, allow_override=True)
    if not _has_positions(gdf):
        raise ValueError(
            f"The coordinates in {path} are not positions in {resolved_crs.name}. A file without a CRS is read in "
            "an assumed one, GeoJSON always as longitude/latitude. Save the file with its CRS."
        )
    return gdf


def _add_points(shape, step: float):
    """Add points to the edges of a shape that are longer than ``step``.

    ``shapely.segmentize`` fails if a line has no length, such as TauDEM's links of one cell, and it can
    crash Python if a part of the shape is empty.
    """

    import numpy as np
    import shapely

    def along(line):
        corners = shapely.get_coordinates(line, include_z=line.has_z)
        pieces = np.ceil(np.hypot(*np.diff(corners[:, :2], axis=0).T) / step).clip(1)
        position = np.append(0, np.cumsum(pieces))
        return np.column_stack([np.interp(np.arange(position[-1] + 1), position, axis) for axis in corners.T])

    if hasattr(shape, "geoms"):
        return type(shape)([_add_points(part, step) for part in shape.geoms if not part.is_empty])
    if shape.geom_type == "Polygon":
        return type(shape)(along(shape.exterior), [along(ring) for ring in shape.interiors])
    return type(shape)(along(shape))


def _convert(gdf, target_crs, site):
    """Convert all points by one operation, the best for ``site``. PROJ itself chooses one for each point.

    ``TransformerGroup`` leaves out the operations by way of WGS 84 that PROJ uses if a datum grid is missing,
    such as those from NAD27 to NAD83. If it has none for the site, convert to WGS 84 and then to the target.
    Heights keep their vertical CRS on this way.
    """

    import numpy as np
    import shapely
    from pyproj import CRS, Transformer
    from pyproj.crs import CompoundCRS
    from pyproj.transformer import TransformerGroup

    if gdf.crs.geodetic_crs == target_crs.geodetic_crs:
        return gdf.to_crs(target_crs)  # No change of datum

    with warnings.catch_warnings(action="ignore"):  # About grids that are not installed
        operations = TransformerGroup(gdf.crs, target_crs, always_xy=True).transformers
    points = shapely.get_coordinates(site.geometry.convex_hull.to_crs(gdf.crs).to_numpy()).T
    by_point, (lon, lat) = (
        np.array(Transformer.from_crs(gdf.crs, crs, always_xy=True).transform(*points))
        for crs in (target_crs, "EPSG:4326")
    )

    def rank(item) -> float:
        there, area = np.array(item.transform(*points)), item.area_of_use
        if np.allclose(there, by_point, rtol=1e-10, atol=1e-8, equal_nan=True):
            return -1.0  # PROJ would choose it for every point
        if item.accuracy < 0 or area is None or not np.isfinite(there).all():
            return math.inf
        inside = (lon - area.west) % 360 <= ((area.east - area.west) % 360 or 360)
        return item.accuracy if (inside & (area.south <= lat) & (lat <= area.north)).all() else math.inf

    ranks = [rank(item) for item in operations]
    best = min(ranks, default=math.inf)
    if best == math.inf:
        wgs84 = CRS("EPSG:4326")
        plane, *height = gdf.crs.sub_crs_list if gdf.crs.is_compound else [gdf.crs]
        target_plane = target_crs.sub_crs_list[0] if target_crs.is_compound else target_crs
        if wgs84 not in (plane, target_plane):
            if height and target_crs.is_compound:
                wgs84 = CompoundCRS("WGS 84 with heights", [wgs84, *height])
            return _convert(_convert(gdf, wgs84, site), target_crs, site)
        raise ValueError(
            f"No datum operation from {gdf.crs.name} to {target_crs.name} covers the whole area of the data. "
            "Convert the files to the datum of the second CRS first."
        )

    operation = operations[ranks.index(best)]

    def move(corners):
        return np.column_stack(operation.transform(*corners.T))

    shapes = [shape and shapely.transform(shape, move, include_z=shape.has_z) for shape in gdf.geometry]
    return gdf.set_geometry(shapes, crs=target_crs)


def reproject(gdf, target_crs, site=None, *, follow_edges: bool = True):
    """Convert a GeoDataFrame with its complete CRS, including a datum shift.

    One datum operation converts all points. Layers that belong together need the same ``site`` for it, by
    default the data itself. An edge that is straight in one CRS is curved in another. ``follow_edges``
    first adds points to long edges, at most a thousandth of the extent apart.

    Raises:
        ValueError: If the CRSs differ and one is missing or local, if coordinates have no position in
            one of them, or if no datum operation covers the site.
    """

    from pyproj import CRS

    site = gdf if site is None else site
    source_crs, target_crs = gdf.crs, CRS.from_user_input(target_crs)
    same = source_crs == target_crs
    if not same and not (is_located(source_crs) and is_located(target_crs)):
        source = source_crs.name if source_crs is not None else "no CRS"
        raise ValueError(
            f"Cannot convert from {source} to {target_crs.name}: a missing or local CRS gives no positions"
        )
    # Check first too: some versions of Shapely turn a point that cannot be converted into an empty one
    known = _has_positions(gdf)
    if known and not same:
        if follow_edges:
            west, south, east, north = gdf.total_bounds
            step = max(east - west, north - south) / 1000.0
            shapes = [_add_points(shape, step) if shape and shape.length > step else shape for shape in gdf.geometry]
            gdf = gdf.set_geometry(shapes, crs=source_crs)
        gdf = _convert(gdf, target_crs, site)
        known = _has_positions(gdf)
    if not known:
        raise ValueError(f"Some coordinates in {source_crs.name} are not positions in {target_crs.name}")
    return gdf


def on_ground(geometries, crs):
    """Return shapes in meters on the ground, as a GeoSeries without missing and empty ones.

    They are converted to an equal-area projection around the first corner, on the ellipsoid of the data
    and without a datum shift. Of a local CRS only the unit is converted.
    """

    import geopandas as gpd
    import shapely
    from pyproj.crs import ProjectedCRS
    from pyproj.crs.coordinate_operation import LambertAzimuthalEqualAreaConversion

    present = [shapely.force_2d(geometry) for geometry in geometries if geometry is not None and not geometry.is_empty]
    if not present:
        return gpd.GeoSeries(present)
    shapes = gpd.GeoDataFrame(geometry=present, crs=crs)
    if not is_located(shapes.crs):
        unit = shapes.crs.axis_info[0].unit_conversion_factor or 1.0
        return shapes.geometry.scale(unit, unit, origin=(0, 0))
    geodetic = shapes.crs.geodetic_crs
    geodetic = geodetic.source_crs or geodetic  # The CRS below a rotated pole
    corner = shapely.points(shapely.get_coordinates(present[0])[0])
    center = reproject(gpd.GeoDataFrame(geometry=[corner], crs=crs), geodetic).geometry.iloc[0]
    degrees = math.degrees(geodetic.axis_info[0].unit_conversion_factor)
    around = LambertAzimuthalEqualAreaConversion(center.y * degrees, center.x * degrees)
    return reproject(shapes, ProjectedCRS(around, geodetic_crs=geodetic)).geometry


def ground_distance(first, second, crs) -> float:
    """Return the shortest distance between two shapes in meters on the ground, or NaN if one is missing."""

    shapes = on_ground([first, second], crs)
    return float(shapes.iloc[0].distance(shapes.iloc[1])) if len(shapes) == 2 else float("nan")


def load_vector(path: Union[str, Path], fallback_crs: Optional[Any] = None):
    """Read a vector file and apply fallback CRS when metadata is missing."""

    import geopandas as gpd

    path = Path(path)
    gdf = gpd.read_file(path)
    resolved_crs = resolve_crs(gdf.crs, fallback_crs)
    if resolved_crs is None:
        raise ValueError(
            f"Could not determine CRS for vector dataset: {path}. Save the file with its CRS or pass fallback_crs. "
            "TauDEM writes outlets and streams in the CRS of its input grid."
        )
    return attach_crs(gdf, resolved_crs, path)


def single_geometry(gdf):
    """Dissolve a GeoDataFrame into one valid geometry."""

    from shapely.ops import unary_union

    geometry = unary_union([geom for geom in gdf.geometry if geom is not None and not geom.is_empty])
    if geometry.is_empty:
        raise ValueError("Dataset does not contain any non-empty geometries")
    if not geometry.is_valid:
        geometry = geometry.buffer(0)
    return geometry


def polygonize_watershed_raster(
    raster_path: Union[str, Path],
    fallback_crs: Optional[Any] = None,
    *,
    positive_only: bool = True,
):
    """Polygonize a watershed grid by dissolving all valid watershed cells."""

    import geopandas as gpd
    import numpy as np
    import rasterio
    from rasterio.features import shapes
    from shapely.geometry import shape
    from shapely.ops import unary_union

    raster_path = Path(raster_path)
    with rasterio.open(raster_path) as src:
        array = src.read(1)
        nodata = src.nodata
        mask = np.ones(array.shape, dtype=bool)
        if nodata is not None:
            mask &= array != nodata
        if positive_only:
            mask &= array > 0
        if not mask.any():
            raise ValueError(f"No watershed cells were found in {raster_path}")

        polygon_geometries = [
            shape(geom)
            for geom, _ in shapes(array.astype("int32"), mask=mask, transform=src.transform)
        ]
        geometry = unary_union(polygon_geometries)
        own_crs, resolved_crs = resolve_crs(src.crs), resolve_crs(src.crs, fallback_crs)
        if resolved_crs is None:
            raise ValueError(f"Could not determine CRS for raster dataset: {raster_path}. Pass it as fallback_crs.")

    if not geometry.is_valid:
        geometry = geometry.buffer(0)
    gdf = gpd.GeoDataFrame({"source": ["watershed_raster"]}, geometry=[geometry], crs=own_crs)
    return attach_crs(gdf, resolved_crs, raster_path)


def polygonize_zone_raster(
    raster_path: Union[str, Path],
    *,
    zone_column: str = "wsno",
):
    """Polygonize integer raster zones and dissolve by zone value."""

    import geopandas as gpd
    import numpy as np
    import rasterio
    from rasterio.features import shapes
    from shapely.geometry import shape

    raster_path = Path(raster_path)
    with rasterio.open(raster_path) as src:
        array = src.read(1)
        nodata = src.nodata
        mask = np.ones(array.shape, dtype=bool)
        if nodata is not None:
            mask &= array != nodata
        if not mask.any():
            raise ValueError(f"No watershed zones were found in {raster_path}")

        records = [
            {zone_column: int(value), "geometry": shape(geom)}
            for geom, value in shapes(array.astype("int32"), mask=mask, transform=src.transform)
        ]
        resolved_crs = resolve_crs(src.crs)
        if resolved_crs is None:
            raise ValueError(f"Could not determine CRS for raster dataset: {raster_path}")

    zones = gpd.GeoDataFrame(records, crs=resolved_crs)
    zones = zones.dissolve(by=zone_column, as_index=False)
    zones["geometry"] = zones.geometry.buffer(0)
    zones[zone_column] = zones[zone_column].astype(int)
    return zones.sort_values(zone_column).reset_index(drop=True)
