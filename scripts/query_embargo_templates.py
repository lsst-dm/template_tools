"""
Query the embargo Butler for deployed templates and produce a JSON data
file with tract corner coordinates for the template coverage dashboard,
plus per-source, per-band HEALPix fractional coverage maps.

Two template sources are queried and kept separate: LSSTCam templates
(``template_coadd`` in ``LSSTCam/templates``) and DECam-based templates
(``template_coadd_decam`` in ``DECam/templates``). Every JSON record
carries a ``source`` key and the summary is keyed by source, then band.
"""

import argparse
import json
import math
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path

import healpy as hp
import hpgeom as hpg
import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402
import numpy as np
from astropy.io import fits

import lsst.daf.butler as dafButler
from lsst.geom import SpherePoint

import common

REPO_ROOT = Path(__file__).resolve().parent.parent
WEB_DIR = REPO_ROOT / "web"
OUTPUT_DIR = REPO_ROOT / "output"

STERADIANS_TO_SQDEG = (180.0 / math.pi) ** 2

# Template sources, in display order. Each maps to the Butler collection
# and dataset type holding its deployed templates.
TEMPLATE_SOURCES = {
    "LSSTCam": {"collection": "LSSTCam/templates", "dataset_type": "template_coadd"},
    "DECam": {"collection": "DECam/templates", "dataset_type": "template_coadd_decam"},
}


def spherical_polygon_area(vertices):
    """Compute area of a convex spherical polygon in steradians.

    Parameters
    ----------
    vertices : list of UnitVector3d
    """
    v = [np.array(vert) for vert in vertices]
    n = len(v)
    if n < 3:
        return 0.0
    area = 0.0
    for i in range(1, n - 1):
        a = v[0]
        b = v[i]
        c = v[i + 1]
        cross = np.cross(b, c)
        dot = np.dot(a, cross)
        denom = 1.0 + np.dot(a, b) + np.dot(a, c) + np.dot(b, c)
        area += 2.0 * math.atan2(dot, denom)
    return abs(area)


def query_template_patches(butler, collection, dataset_type):
    """Query Butler for all template data IDs from one source.

    Parameters
    ----------
    butler : `lsst.daf.butler.Butler`
        Butler to query.
    collection : `str`
        Collection holding the deployed templates.
    dataset_type : `str`
        Dataset type of the templates, e.g. ``template_coadd``.

    Returns
    -------
    patches_by_band : `dict` [`str`, `list` [`dict`]]
        Per-band lists of ``{"tract": int, "patch": int}`` data IDs. Empty
        if the collection does not exist.
    """
    patches_by_band = defaultdict(list)
    try:
        butler.collections.query_info(collection)
    except dafButler.MissingCollectionError:
        print(f"  WARNING: collection {collection} not found; skipping")
        return patches_by_band

    for band in common.BANDS:
        refs = butler.query_datasets(
            dataset_type,
            collections=collection,
            where=f"band='{band}'",
            limit=None,
            explain=False,
        )
        for ref in refs:
            data_id = ref.dataId
            patches_by_band[data_id["band"]].append({
                "tract": data_id["tract"],
                "patch": data_id["patch"],
            })

    return patches_by_band


def get_tract_corners(skymap, patches_by_band, source):
    """Compute RA, Dec corners and patch counts for each tract with coverage.

    Parameters
    ----------
    skymap : `lsst.skymap.BaseSkyMap`
        Skymap used to look up tract geometry.
    patches_by_band : `dict` [`str`, `list` [`dict`]]
        Per-band lists of ``{"tract": int, "patch": int}`` data IDs, as
        returned by `query_template_patches`.
    source : `str`
        Template source name (a key of `TEMPLATE_SOURCES`).

    Returns
    -------
    records : `list` [`dict`]
        One record per (band, tract) with ``source``, ``band``, ``tract``,
        ``corners``, ``n_patches`` (patches with a deployed template) and
        ``n_patches_total`` (patches in the tract), sorted by tract within
        each band.
    """
    records = []
    for band, patches in patches_by_band.items():
        counts = Counter(p["tract"] for p in patches)
        for tract_id in sorted(counts):
            tract_info = skymap[tract_id]
            nx, ny = tract_info.getNumPatches()
            corners = [
                {"ra": ra, "dec": dec}
                for ra, dec in common.tract_corners(tract_info, ndigits=None)
            ]
            records.append({
                "source": source,
                "band": band,
                "tract": tract_id,
                "corners": corners,
                "n_patches": counts[tract_id],
                "n_patches_total": nx*ny,
            })
    return records


def build_summary(skymap, patches_by_band, tracts_by_band):
    """Compute per-band summary statistics including area."""
    summary = {}
    for band in sorted(patches_by_band.keys()):
        area_sr = sum(
            spherical_polygon_area(
                skymap[t].getInnerSkyPolygon().getVertices()
            )
            for t in tracts_by_band[band]
        )
        summary[band] = {
            "n_patches": len(patches_by_band[band]),
            "n_tracts": len(tracts_by_band[band]),
            "area_sqdeg": round(area_sr * STERADIANS_TO_SQDEG, 1),
        }
    return summary


def get_patch_polygons(skymap, patches_by_band):
    """Get RA/Dec polygon vertices for each patch from the skymap."""
    polygons_by_band = defaultdict(list)
    for band, patches in patches_by_band.items():
        for p in patches:
            tract_info = skymap[p["tract"]]
            patch_info = tract_info[p["patch"]]
            vertices = patch_info.inner_sky_polygon.getVertices()
            ra = []
            dec = []
            for v in vertices:
                point = SpherePoint(v)
                ra.append(point.getRa().asDegrees())
                dec.append(point.getDec().asDegrees())
            polygons_by_band[band].append((np.array(ra), np.array(dec)))
    return polygons_by_band


def build_healpix_coverage(patch_polygons_by_band, nside=64):
    """Build per-band HEALPix coverage maps with fractional pixel coverage.

    Uses sub-pixel sampling at 4x the target NSIDE to estimate the fraction
    of each target pixel covered by one or more template patches.
    """
    npix = hpg.nside_to_npixel(nside)
    nside_hi = nside * 4
    n_subpix_per_pix = (nside_hi // nside) ** 2
    order_diff = hpg.nside_to_order(nside_hi) - hpg.nside_to_order(nside)
    bit_shift = 2 * order_diff

    coverage_maps = {}
    for band, polygons in patch_polygons_by_band.items():
        covered_subpix = set()
        for ra, dec in polygons:
            subpixels = hpg.query_polygon(
                nside_hi, ra, dec, inclusive=False, nest=True
            )
            covered_subpix.update(subpixels)

        coverage = np.zeros(npix, dtype=np.float64)
        if covered_subpix:
            subpix_arr = np.array(list(covered_subpix), dtype=np.int64)
            parent_pix = subpix_arr >> bit_shift
            unique, counts = np.unique(parent_pix, return_counts=True)
            coverage[unique] = counts / n_subpix_per_pix

        coverage_maps[band] = coverage

    return coverage_maps


def write_healpix_fits(coverage_map, nside, band, filename, source=None):
    """Write a HEALPix coverage map to a standard FITS binary table."""
    col = fits.Column(name="COVERAGE", format="E", array=coverage_map)
    hdu = fits.BinTableHDU.from_columns([col])
    hdu.header["PIXTYPE"] = "HEALPIX"
    hdu.header["ORDERING"] = "NESTED"
    hdu.header["NSIDE"] = nside
    hdu.header["COORDSYS"] = "C"
    hdu.header["BAND"] = band
    if source:
        hdu.header["SOURCE"] = source
    hdu.writeto(filename, overwrite=True)


# https://rtn-045.lsst.io/#colorblind-friendly-plots
BAND_COLORS = {'u': '#1600ea', 'g': '#31de1f', 'r': '#b52626', 'i': '#370201', 'z': '#ba52ff', 'y': '#61a2b3'}


def make_band_cmap(band):
    """Create a colormap that goes from black to the band's color."""
    from matplotlib.colors import LinearSegmentedColormap
    return LinearSegmentedColormap.from_list(
        f"cmap_{band}", ["#FFFFFF", BAND_COLORS[band]]
    )


def _overplot_plane(lon_array, lat_array, coord_from, color, label):
    """Overplot a great circle (e.g. galactic or ecliptic plane) on a mollview."""
    from astropy.coordinates import SkyCoord
    import astropy.units as u
    if coord_from == "galactic":
        sc = SkyCoord(l=lon_array * u.deg, b=lat_array * u.deg, frame="galactic")
        ra = sc.icrs.ra.deg
        dec = sc.icrs.dec.deg
    elif coord_from == "ecliptic":
        sc = SkyCoord(
            lon=lon_array * u.deg, lat=lat_array * u.deg,
            frame="geocentricmeanecliptic",
        )
        ra = sc.icrs.ra.deg
        dec = sc.icrs.dec.deg
    else:
        ra, dec = lon_array, lat_array
    hp.projplot(ra, dec, lonlat=True, coord="C", color=color,
                linewidth=0.8, alpha=0.7, linestyle="--")
    mid = len(ra) // 4
    hp.projtext(ra[mid], dec[mid], f" {label}", lonlat=True, coord="C",
                fontsize=7, color=color, ha="left", va="bottom")


def write_healpix_png(coverage_map, nside, band, filename, source=None):
    """Render a HEALPix coverage map as a Mollweide projection PNG."""
    cmap = make_band_cmap(band)
    label = f"{source} Template Coverage" if source else "Template Coverage"
    hp.mollview(
        coverage_map,
        nest=True,
        coord=["C"],
        cmap=cmap,
        min=0,
        max=1,
        title=f"{label} — {band} band (NSIDE={nside})",
        unit="Fractional coverage",
        bgcolor="white",
    )
    hp.graticule(dpar=30, dmer=30, coord="C", color="gray", alpha=0.5)
    for dec in [-60, -30, 0, 30, 60]:
        hp.projtext(
            180, dec, f"{dec:+d}°",
            lonlat=True, coord="C", fontsize=8, color="gray",
            ha="right", va="bottom",
        )
    for ra in [0, 60, 120, 180, 240, 300]:
        hp.projtext(
            ra, -2, f"{ra}°",
            lonlat=True, coord="C", fontsize=8, color="gray",
            ha="center", va="top",
        )
    gal_lon = np.linspace(0, 360, 500)
    gal_lat = np.zeros_like(gal_lon)
    _overplot_plane(gal_lon, gal_lat, "galactic", "gray", "Galactic")

    ecl_lon = np.linspace(0, 360, 500)
    ecl_lat = np.zeros_like(ecl_lon)
    _overplot_plane(ecl_lon, ecl_lat, "ecliptic", "gray", "Ecliptic")

    plt.savefig(filename, dpi=150, bbox_inches="tight", facecolor="white")
    plt.close()


def main():
    parser = argparse.ArgumentParser(
        description="Generate template coverage data and HEALPix maps."
    )
    parser.add_argument(
        "--nside", type=int, default=64,
        help="HEALPix NSIDE for coverage maps (default: 64)",
    )
    parser.add_argument(
        "--repo", default="embargo",
        help="Butler repo holding the deployed templates (default: embargo)",
    )
    args = parser.parse_args()

    butler = dafButler.Butler(args.repo)

    patches_by_source = {}
    tracts_by_source = {}
    for source, spec in TEMPLATE_SOURCES.items():
        print(f"Querying {args.repo} Butler for {spec['dataset_type']} in {spec['collection']}...")
        patches_by_band = query_template_patches(butler, spec["collection"], spec["dataset_type"])
        patches_by_source[source] = patches_by_band

        total = sum(len(v) for v in patches_by_band.values())
        print(f"  {source}: found {total} patches across {len(patches_by_band)} bands")

        tracts_by_band = {}
        for band in sorted(patches_by_band.keys()):
            tracts = set(p["tract"] for p in patches_by_band[band])
            tracts_by_band[band] = tracts
            print(f"    {band}: {len(patches_by_band[band])} patches in {len(tracts)} tracts")
        tracts_by_source[source] = tracts_by_band

    print("Loading skymap...")
    skymap = common.load_skymap(args.repo)

    print("Computing tract corners...")
    records = []
    summary = {}
    for source in TEMPLATE_SOURCES:
        records.extend(get_tract_corners(skymap, patches_by_source[source], source))
        summary[source] = build_summary(
            skymap, patches_by_source[source], tracts_by_source[source]
        )

    output = {
        "generated_at": datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC"),
        "sources": list(TEMPLATE_SOURCES),
        "summary": summary,
        "records": records,
    }

    WEB_DIR.mkdir(parents=True, exist_ok=True)
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)

    outfile = WEB_DIR / "deployed_template_data.json"
    with open(outfile, "w") as f:
        json.dump(output, f)

    print(f"Wrote {len(records)} tract records to {outfile}")

    print(f"Computing HEALPix coverage maps (NSIDE={args.nside})...")
    for source in TEMPLATE_SOURCES:
        patch_polygons = get_patch_polygons(skymap, patches_by_source[source])
        coverage_maps = build_healpix_coverage(patch_polygons, nside=args.nside)

        for band, cov_map in coverage_maps.items():
            stem = f"template_coverage_healpix_{source}_{band}_nside{args.nside}"
            fits_fname = OUTPUT_DIR / f"{stem}.fits"
            png_fname = OUTPUT_DIR / f"{stem}.png"
            write_healpix_fits(cov_map, args.nside, band, str(fits_fname), source=source)
            write_healpix_png(cov_map, args.nside, band, str(png_fname), source=source)
            n_covered = np.count_nonzero(cov_map)
            area = n_covered * hpg.nside_to_pixel_area(args.nside, degrees=True)
            print(f"  {source} {band}: {fits_fname}, {png_fname} ({n_covered} pixels, ~{area:.1f} deg²)")

    print("Done.")


if __name__ == "__main__":
    main()
