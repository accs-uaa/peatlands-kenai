# -*- coding: utf-8 -*-
# ---------------------------------------------------------------------------
# Export Sentinel-2 composite imagery
# Author: Timm Nawrocki
# Last Updated: 2026-12-17 (SJ)
# Usage: Must be executed in a Python 3.11+ installation with GDAL 3.9+.
# Description: 'Export Sentinel-2 composite imagery' exports an 2023 midsummer Sentinel-2 image asset to Google Cloud Storage. The Sentinel-2 composite was created for the AKVEG Map statewide workflow.
# ---------------------------------------------------------------------------

# Set environment
import os
os.environ['GDAL_GCS_BINARY_READ'] = 'YES'

# Import packages
import time
from osgeo import gdal
import rasterio
from google.cloud import storage
from akutils import *

# Configure GDAL
gdal.UseExceptions()
gdal.SetCacheMax(1073741824) # Cap GDAL memory cache at 1 GB

# Define nodata value
nodata_value = -32768

#### SET UP DIRECTORIES, FILES, AND FIELDS
####____________________________________________________

# Initialize GCS Client
storage_client = storage.Client()

# Define GCS base name
gcs_base = 'gs://regional-kenai'

# Define final GCS path for the output
output_name = 'sentinel2_gcs_1m_3338.tif'
final_gcs_output = f'{gcs_base}/image_data/{output_name}'

# Set root directory
drive = '/home'
root_folder = 'twnawrocki'

# Define folder structure
region_folder = os.path.join(drive, root_folder, 'regional-kenai/region_data')
vrt_folder = os.path.join(drive, root_folder, 'regional-kenai/vrt_data')
output_folder = os.path.join(drive, root_folder, 'regional-kenai/image_data')

# Define input files
area_input = os.path.join(region_folder, 'lowerkenai_domain_1m_3338.tif')

# Define intermediate files
s2_median_vrt = os.path.join(vrt_folder, 's2_median.vrt')
s2_intermediate = os.path.join(output_folder, 'sentinel2_inter_1m_3338.tif')

# Define output files
s2_output = os.path.join(output_folder, output_name)

# Define target resolution in meters
resolution_m = 1

# Define target Sentinel-2 band names (Blue, Green, Red, NIR)
target_band_names = ['B2', 'B3', 'B4', 'B8']

#### PREPARE RASTER COVARIATES
####____________________________________________________

# Set VRT configuration
vrt_options = gdal.BuildVRTOptions(resampleAlg='cubicspline', resolution='highest')

# Compile network paths for Sentinel-2 median composite tiles
print('Compiling network paths...')
s2_median_paths = get_vsi_paths('akveg-data', 's2_sr_2019_2023_median_v20240724/', storage_client)

# Create virtual raster for S2 growing season median covariates if missing
if not os.path.exists(s2_median_vrt):
    print('Building virtual raster for S2 median covariates...')
    start_time = time.time()
    vrt_ds = gdal.BuildVRT(s2_median_vrt, s2_median_paths, options=vrt_options)
    vrt_ds = None
    end_timing(start_time)

# Read source band descriptions from first tile
with rasterio.open(s2_median_paths[0]) as src_tile:
    source_descriptions = src_tile.descriptions

# Transfer band descriptions to VRT
needs_desc_update = False
with rasterio.open(s2_median_vrt) as vrt_check:
    if any(desc is None for desc in vrt_check.descriptions):
        needs_desc_update = True
if needs_desc_update:
    print('Transferring band descriptions to VRT metadata...')
    vrt_ds = gdal.Open(s2_median_vrt, gdal.GA_Update)
    for idx, desc in enumerate(source_descriptions, start=1):
        if desc:
            vrt_ds.GetRasterBand(idx).SetDescription(desc)
    vrt_ds = None

# Identify band indices corresponding to B2, B3, B4, and B8
src_bands = []
with rasterio.open(s2_median_vrt) as vrt_src:
    vrt_descriptions = vrt_src.descriptions
    for band_name in target_band_names:
        if band_name in vrt_descriptions:
            src_bands.append(vrt_descriptions.index(band_name) + 1)
        else:
            raise ValueError(f'Target band {band_name} not found in VRT band descriptions: {vrt_descriptions}')

#### EXTRACT AND RESAMPLE RASTER DATA
####____________________________________________________

# Read domain raster bounds and CRS
print('Extracting and upscaling Sentinel-2 composite to 2.5m resolution...')
start_time = time.time()
with rasterio.open(area_input) as area_data:
    area_bounds = area_data.bounds
    target_crs = area_data.crs

# Establish warp options directly to the target domain extent and 2.5 m resolution
warp_options = gdal.WarpOptions(
    format='GTiff',
    outputBounds=[area_bounds.left, area_bounds.bottom, area_bounds.right, area_bounds.top],
    xRes=resolution_m,
    yRes=resolution_m,
    dstSRS=target_crs.to_wkt(),
    srcBands=src_bands,
    resampleAlg='cubicspline',
    dstNodata=nodata_value,
    creationOptions=[
        'COMPRESS=LZW',
        'PREDICTOR=2',
        'BIGTIFF=YES',
        'TILED=YES',
        'BLOCKXSIZE=512',
        'BLOCKYSIZE=512'
    ]
)

# Execute direct warp to intermediate raster
warp_ds = gdal.Warp(s2_intermediate, s2_median_vrt, options=warp_options)

# Update band descriptions on intermediate raster to match selected bands
for idx, band_name in enumerate(target_band_names, start=1):
    warp_ds.GetRasterBand(idx).SetDescription(band_name)
warp_ds = None
end_timing(start_time)

#### PROCESS CLOUD-OPTIMIZED GEOTIFFS
####____________________________________________________

# Set translation options for GDAL COG driver
cog_options = gdal.TranslateOptions(
    format='COG',
    creationOptions=[
        'COMPRESS=DEFLATE',
        'PREDICTOR=YES',
        'BLOCKSIZE=512',
        'NUM_THREADS=ALL_CPUS',
        'BIGTIFF=YES',
        'RESAMPLING=AVERAGE',
        'OVERVIEW_RESAMPLING=AVERAGE'
    ]
)

# Translate raster to cloud-optimized geotiff
print('Creating cloud-optimized geotiff...')
start_time = time.time()
cog_ds = gdal.Translate(s2_output, s2_intermediate, options=cog_options)
cog_ds = None
end_timing(start_time)

# Remove intermediate dataset
if os.path.exists(s2_intermediate):
    os.remove(s2_intermediate)

# Upload dataset to Google Cloud Storage
print('Uploading final Sentinel-2 median 1m raster to GCS...')
start_time = time.time()
upload_to_gcs(s2_output, final_gcs_output, storage_client)
end_timing(start_time)
