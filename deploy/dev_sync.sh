#!/bin/bash
cd "$(dirname "$0")/.." || exit 1
dest=~/public_html/dev_template_coverage
rsync -av web/template_coverage.html web/aladin_config.js web/deployed_template_data.json web/template_area_history.csv "$dest"/
# Serve the dashboard at the bare directory URL too.
cp web/template_coverage.html "$dest"/index.html
chmod a+r "$dest"/template_coverage.html "$dest"/index.html
chmod a+r "$dest"/aladin_config.js
chmod a+r "$dest"/deployed_template_data.json
chmod a+r "$dest"/template_area_history.csv
