#!/usr/bin/env python
# This file is part of template_tools.
#
# Developed for the LSST Data Management System.
# This product includes software developed by the LSST Project
# (https://www.lsst.org).
# See the COPYRIGHT file at the top-level directory of this distribution
# for details of code ownership.
#
# This program is free software: you can redistribute it and/or modify
# it under the terms of the GNU General Public License as published by
# the Free Software Foundation, either version 3 of the License, or
# (at your option) any later version.
#
# This program is distributed in the hope that it will be useful,
# but WITHOUT ANY WARRANTY; without even the implied warranty of
# MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
# GNU General Public License for more details.
#
# You should have received a copy of the GNU General Public License
# along with this program.  If not, see <https://www.gnu.org/licenses/>.


"""Tag the accepted tracts of a band of LSSTCam templates.

The script reads the tracts accepted by template curation from a CSV file
with a ``tract`` column, and tags every template in the input collection on
one of those tracts into a new TAGGED collection. The templates are tagged,
not copied.

The input collection is the CHAINED output of a template-building run, e.g.
``LSSTCam/runs/template/z/w_2026_48/DM-57356``. Where runs in the chain
hold templates for the same patch, only the first one found is tagged. The
TAGGED collection is named after the input with ``/release_<NN>`` appended,
e.g. ``LSSTCam/runs/template/z/w_2026_48/DM-57356/release_01``, where
``<NN>`` is ``--release-version`` (default 1).

Each input collection holds templates in a single band. The band and dataset
type must both be given; the skymap defaults to ``lsst_cells_v2``. The
script exits without writing anything if the band in the input collection
name differs, or if the input collection holds templates of that dataset
type and skymap in any other band.

The script also lists each tract to be tagged that already has a template of
that dataset type, band and skymap in any collection in
``LSSTCam/templates_prep``, with the collections that hold it. It then exits
without writing anything, or, with ``--drop-conflicting-tracts``, leaves
those tracts out of the TAGGED collection. The script does not add the
TAGGED collection to the chain; it prints the command that prepends it.
"""

import argparse
import csv
import logging
import re
import sys
from collections import Counter

from lsst.daf.butler import Butler, CollectionType
from lsst.daf.butler.registry import MissingCollectionError


_log = logging.getLogger("tag_lsstcam_templates")


def add_arguments(parser):
    """Add the arguments shared by the LSSTCam template tagging scripts.

    Parameters
    ----------
    parser : `argparse.ArgumentParser`
        The parser to add to.
    """
    parser.add_argument("repo", help="An existing data repository, e.g. 'main'.")
    parser.add_argument(
        "input_collection",
        help="The CHAINED collection holding the new templates, "
        "e.g. LSSTCam/runs/template/z/w_2026_48/DM-57356.",
    )
    parser.add_argument("tracts", help="A CSV file of accepted tracts, with a 'tract' column.")
    parser.add_argument("--band", required=True, help="The band of the templates, e.g. 'z'.")
    parser.add_argument(
        "--dataset-type", required=True, help="The dataset type of the templates, e.g. template_coadd."
    )
    parser.add_argument(
        "--skymap", default="lsst_cells_v2", help="The skymap of the templates (default: %(default)s)."
    )
    parser.add_argument(
        "--release-version",
        type=int,
        default=1,
        help="The release number appended to the input collection name as release_<NN> "
        "(default: %(default)s).",
    )
    parser.add_argument(
        "--chain",
        default="LSSTCam/templates_prep",
        help="The CHAINED collection of deployed templates to check against and to name in the "
        "printed command (default: %(default)s).",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Report which templates would be tagged without writing to the repository.",
    )


def _make_parser():
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    add_arguments(parser)
    parser.add_argument(
        "--drop-conflicting-tracts",
        action="store_true",
        help="Leave out tracts that already have templates in the chain, instead of exiting.",
    )
    return parser


def read_tracts(path):
    """Read the accepted tracts from a CSV file.

    Parameters
    ----------
    path : `str`
        The CSV file. It must have a ``tract`` column; other columns are
        ignored, as are rows with an empty ``tract``.

    Returns
    -------
    tracts : `set` [`int`]
        The accepted tracts.
    """
    with open(path, newline="") as f:
        reader = csv.DictReader(f)
        if reader.fieldnames is None or "tract" not in reader.fieldnames:
            raise ValueError(f"{path} has no 'tract' column.")
        tracts = set()
        for line, row in enumerate(reader, start=2):
            value = (row["tract"] or "").strip()
            if not value:
                continue
            try:
                tracts.add(int(value))
            except ValueError:
                raise ValueError(f"{path}, line {line}: tract {value!r} is not an integer.") from None
    if not tracts:
        raise ValueError(f"{path} lists no tracts.")
    return tracts


def band_from_collection(name):
    """Return the band in a template-building collection name.

    Parameters
    ----------
    name : `str`
        The collection name, e.g. ``LSSTCam/runs/template/z/w_2026_48/DM-57356``.

    Returns
    -------
    band : `str` or `None`
        The path component after ``LSSTCam/runs/template``, or `None` if the
        name does not start with that prefix.
    """
    parts = name.split("/")
    if len(parts) > 3 and parts[:3] == ["LSSTCam", "runs", "template"]:
        return parts[3]
    return None


def get_tagged_name(input_collection, release_version):
    """Return the TAGGED collection name for an input collection.

    Parameters
    ----------
    input_collection : `str`
        The input CHAINED collection.
    release_version : `int`
        The release number, at least 1.

    Returns
    -------
    tagged_collection : `str`
        The input collection name with ``/release_<NN>`` appended.
    """
    if release_version < 1:
        raise ValueError(f"release version must be at least 1, not {release_version}.")
    return f"{input_collection.rstrip('/')}/release_{release_version:02d}"


def get_max_release(butler, input_collection):
    """Return the highest release number in use for an input collection.

    Parameters
    ----------
    butler : `lsst.daf.butler.Butler`
        The butler to query.
    input_collection : `str`
        The input CHAINED collection.

    Returns
    -------
    max_release : `int` or `None`
        The highest ``<NN>`` among existing collections named
        ``<input_collection>/release_<NN>``, or `None` if there are none.
    """
    base = input_collection.rstrip("/")
    pattern = re.compile(rf"{re.escape(base)}/release_(\d+)")
    releases = [
        int(match.group(1))
        for name in butler.collections.query(f"{base}/release_*")
        if (match := pattern.fullmatch(name))
    ]
    return max(releases, default=None)


def check_collection(butler, name, expected=None):
    """Return whether a collection exists, exiting if it has the wrong type.

    Parameters
    ----------
    butler : `lsst.daf.butler.Butler`
        The butler to query.
    name : `str`
        The collection name.
    expected : `lsst.daf.butler.CollectionType`, optional
        The required collection type, if any.

    Returns
    -------
    exists : `bool`
        Whether the collection exists.
    """
    try:
        info = butler.collections.get_info(name)
    except MissingCollectionError:
        return False
    if expected is not None and info.type != expected:
        _log.error("Collection %s is %s, expected %s.", name, info.type.name, expected.name)
        sys.exit(1)
    return True


def select_templates(refs, band, tracts):
    """Select the templates on the accepted tracts.

    Parameters
    ----------
    refs : `list` [`lsst.daf.butler.DatasetRef`]
        All templates of the dataset type and skymap in the input
        collection.
    band : `str`
        The band the templates must all have.
    tracts : `set` [`int`]
        The accepted tracts.

    Returns
    -------
    selected : `list` [`lsst.daf.butler.DatasetRef`]
        The templates on the accepted tracts.
    missing : `set` [`int`]
        The accepted tracts with no template in the input.
    rejected : `set` [`int`]
        The tracts with templates in the input that were not accepted.

    Raises
    ------
    ValueError
        Raised if any template is in a band other than ``band``.
    """
    bands = {ref.dataId["band"] for ref in refs}
    if bands != {band}:
        raise ValueError(f"expected only band {band}, found band(s) {', '.join(sorted(bands))}")
    selected = [ref for ref in refs if ref.dataId["tract"] in tracts]
    found = {ref.dataId["tract"] for ref in refs}
    return selected, tracts - found, found - tracts


def find_existing(butler, chain, dataset_type, skymap, band, tracts):
    """Find the tracts that already have templates in a chain.

    Parameters
    ----------
    butler : `lsst.daf.butler.Butler`
        The butler to query.
    chain : `str`
        The CHAINED collection to search. Nested chains are searched too.
    dataset_type : `str`
        The dataset type of the templates.
    skymap : `str`
        The skymap of the tracts.
    band : `str`
        The band of the templates.
    tracts : `set` [`int`]
        The tracts to look for.

    Returns
    -------
    existing : `dict` [`int`, `dict` [`str`, `set` [`int`]]]
        The tracts with at least one template in the chain. Each maps the
        collections in the chain that hold templates on it, in chain order,
        to the patches they hold.
    """
    existing = {}
    for member in butler.collections.query(chain, flatten_chains=True):
        if dataset_type not in butler.registry.getCollectionSummary(member).dataset_types.names:
            continue
        refs = butler.query_datasets(
            dataset_type,
            collections=member,
            find_first=False,
            data_id={"skymap": skymap, "band": band},
            where="tract IN (:tracts)",
            bind={"tracts": tracts},
            limit=None,
            explain=False,
        )
        for ref in refs:
            patches = existing.setdefault(ref.dataId["tract"], {}).setdefault(member, set())
            patches.add(ref.dataId["patch"])
    return existing


def prepare(parser, args, log):
    """Check the inputs and select the templates on the accepted tracts.

    Parameters
    ----------
    parser : `argparse.ArgumentParser`
        The parser, to report argument errors.
    args : `argparse.Namespace`
        The parsed arguments from `add_arguments`.
    log : `logging.Logger`
        The logger to report to.

    Returns
    -------
    butler : `lsst.daf.butler.Butler`
        The butler, writeable unless this is a dry run.
    tagged_collection : `str`
        The TAGGED collection to create.
    selected : `list` [`lsst.daf.butler.DatasetRef`]
        The templates on the accepted tracts, one per patch.

    Notes
    -----
    Exits if an input is invalid or the TAGGED collection already exists.
    """
    try:
        tagged_collection = get_tagged_name(args.input_collection, args.release_version)
    except ValueError as e:
        parser.error(str(e))

    try:
        tracts = read_tracts(args.tracts)
    except (OSError, ValueError) as e:
        parser.error(str(e))
    log.info("Read %d accepted tracts from %s.", len(tracts), args.tracts)
    name_band = band_from_collection(args.input_collection)
    if name_band is None:
        log.warning(
            "Input collection %s is not of the form LSSTCam/runs/template/<band>/...; "
            "checking the band of its datasets only.",
            args.input_collection,
        )
    elif name_band != args.band:
        parser.error(f"input collection {args.input_collection} is for band {name_band}, not {args.band}.")

    butler = Butler(args.repo, writeable=not args.dry_run)
    if not check_collection(butler, args.input_collection, CollectionType.CHAINED):
        log.error("Collection %s does not exist.", args.input_collection)
        sys.exit(1)
    if check_collection(butler, tagged_collection):
        max_release = get_max_release(butler, args.input_collection)
        log.error(
            "Collection %s already exists; the highest release of %s is release_%02d. "
            "Rerun with --release-version %d. Aborting.",
            tagged_collection,
            args.input_collection,
            max_release,
            max_release + 1,
        )
        sys.exit(1)
    if not check_collection(butler, args.chain, CollectionType.CHAINED):
        log.error("Collection %s does not exist.", args.chain)
        sys.exit(1)

    refs = butler.query_datasets(
        args.dataset_type,
        collections=args.input_collection,
        data_id={"skymap": args.skymap},
        limit=None,
        explain=False,
    )
    if not refs:
        log.error(
            "No %s datasets with skymap %s in %s.", args.dataset_type, args.skymap, args.input_collection
        )
        sys.exit(1)
    try:
        selected, missing, rejected = select_templates(refs, args.band, tracts)
    except ValueError as e:
        log.error("%s datasets in %s: %s. Aborting.", args.dataset_type, args.input_collection, e)
        sys.exit(1)

    n_tracts = len(tracts) - len(missing)
    log.info(
        "Found %d %s datasets in band %s on %d tracts in %s.",
        len(refs),
        args.dataset_type,
        args.band,
        n_tracts + len(rejected),
        args.input_collection,
    )
    if rejected:
        log.info(
            "Leaving out %d tracts not accepted: %s.", len(rejected), " ".join(map(str, sorted(rejected)))
        )
    if missing:
        log.warning(
            "%d accepted tracts have no templates in %s: %s.",
            len(missing),
            args.input_collection,
            " ".join(map(str, sorted(missing))),
        )
    log.info("Selected %d of %d datasets, on %d tracts.", len(selected), len(refs), n_tracts)
    for run, count in sorted(Counter(ref.run for ref in selected).items()):
        log.info("  %d from %s", count, run)
    all_refs = butler.query_datasets(
        args.dataset_type,
        collections=args.input_collection,
        find_first=False,
        data_id={"skymap": args.skymap},
        where="tract IN (:tracts)",
        bind={"tracts": tracts},
        limit=None,
        explain=False,
    )
    n_shadowed = len(all_refs) - len(selected)
    if n_shadowed:
        log.info(
            "Not tagging %d templates on the accepted tracts that are hidden by a template for the "
            "same patch in a collection earlier in the chain.",
            n_shadowed,
        )
    return butler, tagged_collection, selected


def tag_templates(butler, args, tagged_collection, selected, log):
    """Tag templates into a new TAGGED collection.

    Parameters
    ----------
    butler : `lsst.daf.butler.Butler`
        The butler to write to.
    args : `argparse.Namespace`
        The parsed arguments from `add_arguments`.
    tagged_collection : `str`
        The TAGGED collection to create.
    selected : `list` [`lsst.daf.butler.DatasetRef`]
        The templates to tag.
    log : `logging.Logger`
        The logger to report to.
    """
    if args.dry_run:
        log.info("Dry run: would tag %d datasets into %s.", len(selected), tagged_collection)
        return

    # One transaction, so a failure leaves no partial collection to block a
    # rerun.
    with butler.transaction():
        butler.collections.register(tagged_collection, type=CollectionType.TAGGED)
        butler.registry.associate(tagged_collection, selected)
    log.info("Tagged %d datasets into %s.", len(selected), tagged_collection)
    log.info(
        "To deploy them, run:\n    butler collection-chain %s --mode prepend %s %s",
        args.repo,
        args.chain,
        tagged_collection,
    )


def main():
    logging.basicConfig(level=logging.INFO, stream=sys.stdout)
    parser = _make_parser()
    args = parser.parse_args()
    butler, tagged_collection, selected = prepare(parser, args, _log)

    if not selected:
        _log.warning("No templates selected; nothing to tag.")
        return
    existing = find_existing(
        butler,
        args.chain,
        args.dataset_type,
        args.skymap,
        args.band,
        {ref.dataId["tract"] for ref in selected},
    )
    if existing:
        details = "\n".join(
            f"    tract {tract}: {', '.join(collections)}" for tract, collections in sorted(existing.items())
        )
        report = (
            f"{len(existing)} of the tracts to tag already have {args.dataset_type} templates in band "
            f"{args.band} in {args.chain}:\n{details}\nTracts: {' '.join(map(str, sorted(existing)))}"
        )
        if not args.drop_conflicting_tracts:
            _log.error(
                "%s\nRemove these tracts from %s, or remove their templates from %s, and rerun; "
                "or rerun with --drop-conflicting-tracts to leave them out. Nothing was written.",
                report,
                args.tracts,
                args.chain,
            )
            sys.exit(1)
        n_selected = len(selected)
        selected = [ref for ref in selected if ref.dataId["tract"] not in existing]
        _log.warning(
            "%s\nLeaving out the %d datasets on these tracts; %d datasets remain.",
            report,
            n_selected - len(selected),
            len(selected),
        )
        if not selected:
            _log.warning("No templates left to tag.")
            return
    else:
        _log.info("None of the tracts to tag have %s templates in %s.", args.dataset_type, args.chain)
    tag_templates(butler, args, tagged_collection, selected, _log)


if __name__ == "__main__":
    main()
