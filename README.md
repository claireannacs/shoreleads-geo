# ShoreLeads Geo

Geospatial data tooling for Ontario: the public part of the ShoreLeads
data pipeline. It loads municipal boundaries and an orthophoto tile index into
PostGIS, and extracts features from OpenStreetMap files.

## What's here

- **CRS handling** (`data-pipeline/src/common/geo.py`): reads the projection
  from the raster header where possible, otherwise derives the UTM zone, and
  refuses to reproject geometry that straddles two zones.
- **Idempotent PostGIS loaders** (`data-pipeline/src/tile_selection/`): atomic
  upserts, plus tile-to-municipality assignment by largest overlap area.
- **OpenStreetMap extraction** (`data-pipeline/src/common/osm_extract.py`):
  filters local `.osm.pbf` files for buildings, land use and water.
- **R2/S3 storage wrapper** (`data-pipeline/src/common/storage.py`): checksums,
  consistent keys, and real 404s kept distinct from other failures.
- **Schema and migrations** (`backend/`): SQLAlchemy models and Alembic, with
  tests that detect drift between the two workspaces.

The configured municipalities are examples. All test fixtures are synthetic and
contain no real boundary, tile or OpenStreetMap data.

## Setup

Requires Docker, conda and Python 3.11+.

```bash
# Database
cp backend/.env.example backend/.env
docker compose up -d postgres

# Schema
cd backend
python -m venv .venv && source .venv/bin/activate
pip install -e ".[dev]"
alembic upgrade head
deactivate

# Pipeline
cd ../data-pipeline
cp .env.example .env
conda env create -f environment.yml
conda activate shoreleads-geo
```

## Tests

From `data-pipeline/`:

```bash
pytest -m "not integration"   # no database needed
pytest -m integration         # needs the migrated database above
```

## Loading data

Download the source layers from Ontario GeoHub as GeoJSON, then, from
`data-pipeline/`:

```bash
python -m src.tile_selection.load_municipalities --input <boundaries.geojson>
python -m src.tile_selection.load_tile_index --input <tile_index.geojson>
```

Both accept `--dry-run`. Load municipalities first.

## Known limitation

Water extraction reads closed ways only. Lakes mapped as multipolygon relations
are not assembled; a test documents this.

## Data sources

No source data is included. If you download it, its own terms apply:

- Ontario GeoHub: Open Government Licence – Ontario
- OpenStreetMap: © OpenStreetMap contributors, ODbL

## Licence

All rights reserved. See [LICENSE](LICENSE).
