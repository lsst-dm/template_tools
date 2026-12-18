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


"""Tag new patches of LSSTCam templates on tracts that already have some.

This is the counterpart of ``tag_lsstcam_templates.py``, which tags the
accepted tracts that have no templates in ``LSSTCam/templates_prep`` and
leaves out the rest with ``--drop-conflicting-tracts``. This script takes the
same arguments and tags only the accepted tracts that already have
templates of that dataset type, band and skymap in some collection in
``LSSTCam/templates_prep``. On those tracts, it tags only the templates for
patches that no collection in ``LSSTCam/templates_prep`` has yet.

The TAGGED collection is named after the input with ``/release_<NN>``
appended, as in ``tag_lsstcam_templates.py``; the two scripts share release
numbers, so give each run a ``--release-version`` that is not in use yet.

The script logs a table with one row per tract: the patches with a template
in the input, the patches kept and the patches dropped because the chain
already has them, and the collections in the chain that hold templates on
the tract. It exits without writing anything under the same conditions as
``tag_lsstcam_templates.py``, and does not add the TAGGED collection to the
chain; it prints the command that prepends it.
"""

import argparse
import logging
import sys
from collections import defaultdict

from tag_lsstcam_templates import add_arguments, find_existing, prepare, tag_templates


_log = logging.getLogger("tag_lsstcam_template_patches")


def _make_parser():
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    add_arguments(parser)
    return parser


def select_new_patches(selected, existing):
    """Select the templates for patches the chain does not have yet.

    Parameters
    ----------
    selected : `list` [`lsst.daf.butler.DatasetRef`]
        The templates on the accepted tracts, one per patch.
    existing : `dict` [`int`, `dict` [`str`, `set` [`int`]]]
        The patches already in the chain, from `find_existing`.

    Returns
    -------
    kept : `list` [`lsst.daf.butler.DatasetRef`]
        The templates on tracts in ``existing`` for patches not in it.
    rows : `list` [`tuple`]
        One (tract, n_input, n_kept, n_dropped, collections) row per tract
        in ``existing`` that has templates in ``selected``.
    """
    by_tract = defaultdict(list)
    for ref in selected:
        by_tract[ref.dataId["tract"]].append(ref)
    kept = []
    rows = []
    for tract in sorted(set(by_tract) & set(existing)):
        covered = set().union(*existing[tract].values())
        refs = by_tract[tract]
        new = [ref for ref in refs if ref.dataId["patch"] not in covered]
        kept.extend(new)
        rows.append((tract, len(refs), len(new), len(refs) - len(new), list(existing[tract])))
    return kept, rows


def format_patch_table(rows):
    """Format the per-tract patch counts.

    Parameters
    ----------
    rows : `list` [`tuple`]
        The rows from `select_new_patches`.

    Returns
    -------
    table : `str`
        One line per tract, then a line of totals.
    """
    lines = [f"{'tract':>6}{'input':>7}{'kept':>6}{'dropped':>9}  existing collections"]
    for tract, n_input, n_kept, n_dropped, collections in rows:
        lines.append(f"{tract:>6}{n_input:>7}{n_kept:>6}{n_dropped:>9}  {', '.join(collections)}")
    totals = [sum(row[i] for row in rows) for i in (1, 2, 3)]
    lines.append(f"{'all':>6}{totals[0]:>7}{totals[1]:>6}{totals[2]:>9}")
    return "\n".join(lines)


def main():
    logging.basicConfig(level=logging.INFO, stream=sys.stdout)
    parser = _make_parser()
    args = parser.parse_args()
    butler, tagged_collection, selected = prepare(parser, args, _log)

    if not selected:
        _log.warning("No templates selected; nothing to tag.")
        return
    tracts = {ref.dataId["tract"] for ref in selected}
    existing = find_existing(butler, args.chain, args.dataset_type, args.skymap, args.band, tracts)
    if not existing:
        _log.warning(
            "None of the tracts to tag have %s templates in band %s in %s; nothing to tag. "
            "Use tag_lsstcam_templates.py for these tracts.",
            args.dataset_type,
            args.band,
            args.chain,
        )
        return
    others = tracts - set(existing)
    if others:
        _log.info(
            "Leaving out %d tracts with no templates in %s (tag them with tag_lsstcam_templates.py): %s.",
            len(others),
            args.chain,
            " ".join(map(str, sorted(others))),
        )

    kept, rows = select_new_patches(selected, existing)
    _log.info(
        "Patches on the %d tracts that already have %s templates in band %s in %s:\n%s",
        len(rows),
        args.dataset_type,
        args.band,
        args.chain,
        format_patch_table(rows),
    )
    if not kept:
        _log.warning("Every patch with a template in the input is already in %s; nothing to tag.", args.chain)
        return
    tag_templates(butler, args, tagged_collection, kept, _log)


if __name__ == "__main__":
    main()
