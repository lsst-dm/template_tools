#!/bin/bash
cd "$(dirname "$0")/.." || exit 1
rsync -av web/template_coverage.html web/aladin_config.js web/deployed_template_data.json web/template_area_history.csv ~/public_html/dev_template_coverage/
chmod a+r ~/public_html/dev_template_coverage/template_coverage.html
chmod a+r ~/public_html/dev_template_coverage/aladin_config.js
chmod a+r ~/public_html/dev_template_coverage/deployed_template_data.json
chmod a+r ~/public_html/dev_template_coverage/template_area_history.csv
