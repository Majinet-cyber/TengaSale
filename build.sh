#!/usr/bin/env bash
set -o errexit

cd tengasale

pip install -r requirements.txt
python manage.py collectstatic --no-input
python manage.py migrate
python manage.py seed_malawi_locations
# Read-only: records whether Upya really answers. Never blocks a release.
python manage.py upya_verify --trigger deploy || true
