# -*- coding: utf-8 -*-
# ---------------------------------------------------------------------------
# Compile final image composite
# Author: Timm Nawrocki
# Last Updated: 2026-11-10
# Usage: Must be executed in a Python 3.11+ installation with GDAL 3.9+.
# Description: 'Compile final image composite' compiles the Vivid 2023 and custom composite images using the image selection raster to inform which data to retain.
# ---------------------------------------------------------------------------

# Import packages
import glob
import os
import time
import numpy as np
from osgeo import gdal
import rasterio
from google.cloud import storage
from akutils import *

# Configure GDAL
gdal.UseExceptions()

# Define nodata value
nodata_value = -32768

# Define target resolution in meters
resolution_m = 2.5

#### SET UP DIRECTORIES, FILES, AND FIELDS
####____________________________________________________

# Initialize GCS Client
storage_client = storage.Client()

# Define GCS base name
gcs_base = 'gs://nwi-yukonflats'

# Define final GCS path for the output
output_name = 'composite_2p5m_3338.tif'
final_gcs_output = f'{gcs_base}/image_data/{output_name}'

# Set root directory
drive = '/home'
root_folder = 'twnawrocki'

# Define folder structure
region_folder = os.path.join(drive, root_folder, 'nwi_yukonflats/region_data')
image_folder = os.path.join(drive, root_folder, 'nwi_yukonflats/image_data')
vrt_folder = os.path.join(drive, root_folder, 'nwi_yukonflats/vrt_data')

# Define input files
area_input = os.path.join(region_folder, 'yukonflats_domain_2p5m_3338.tif')
select_input = os.path.join(image_folder, 'vivid2023_omission_2p5m_3338.tif')
vivid_input = os.path.join(image_folder, 'vivid2023_1m_3338.tif')
sentinel_input = os.path.join(image_folder, 'sentinel2_gsm_2p5m_3338.tif')

# Define intermediate files
vivid_vrt = os.path.join(vrt_folder, 'vivid2023_2p5m_3338.vrt')
merged_intermediate = os.path.join(image_folder, 'image_merged.tif')

# Define output files
image_output = os.path.join(image_folder, output_name)

#### PROCESS MERGED RASTER
####____________________________________________________

# Read area bounds
area_bounds = raster_bounds(area_input)

# Create Vivid VRT if it does not already exist
if not os.path.exists(vivid_vrt):
    print('Building virtual raster for Vivid composite...')
    start_time = time.time()

    # Set VRT configuration
    vrt_options = gdal.BuildVRTOptions(resampleAlg='average',
                                       resolution='user',
                                       xRes=resolution_m,
                                       yRes=resolution_m,
                                       srcNodata=nodata_value,
                                       VRTNodata=nodata_value,
                                       outputBounds=area_bounds,
                                       outputSRS='EPSG:3338')

    # Create virtual raster for rescaled Vivid 2023 composite
    vrt_ds = gdal.BuildVRT(vivid_vrt, vivid_input, options=vrt_options)
    vrt_ds = None
    end_timing(start_time)

# Create merged image if it does not already exist
if not os.path.exists(merged_intermediate):
    print(f'Merging image datasets...')
    start_time = time.time()

    # Merge image datasets
    area_raster = rasterio.open(area_input)
    output_profile = area_raster.profile.copy()
    output_profile.update({
        'count': 4,
        'nodata': nodata_value,
        'dtype': 'int16',
        'compress': 'lzw',
        'predictor': 2,
        'bigtiff': 'YES',
        'tiled': True,
        'blockxsize': 512,
        'blockysize': 512
    })

    # Prepare raster data
    select_raster = rasterio.open(select_input)
    vivid_raster = rasterio.open(vivid_vrt)
    sentinel_raster = rasterio.open(sentinel_input)

    # Combine image rasters
    with rasterio.open(merged_intermediate, 'w', **output_profile) as dst:
        # Find number of raster blocks
        window_list = []
        for block_index, window in area_raster.block_windows(1):
            window_list.append(window)
        # Iterate processing through raster blocks
        count = 1
        progress = 0
        for block_index, window in area_raster.block_windows(1):
            # Read area block as 3D array (1, height, width) for smooth 4-band broadcasting
            area_data = area_raster.read(window=window)
            select_block = select_raster.read(window=window)

            # Read 4 bands using the identical grid window
            vivid_data = vivid_raster.read(window=window, out_dtype='int16')
            sentinel_data = sentinel_raster.read(window=window, out_dtype='int16')

            # Re-scale Sentinel-2 data to match Vivid 2023 imagery
            sentinel_scaled = np.where(
                sentinel_data == nodata_value,
                nodata_value,
                np.round(sentinel_data.astype('float32') * 0.167).astype(np.int16)
            )

            # Select images
            image_data = np.where(select_block == 2, sentinel_scaled, vivid_data)

            # Enforce study area boundary
            image_data = np.where(area_data == 1, image_data, nodata_value)

            # Write 4 band output
            dst.write(image_data, window=window)

            # Report progress
            count, progress = raster_block_progress(100, len(window_list), count, progress)
    end_timing(start_time)

    # Close rasters
    for raster in [area_raster, select_raster, vivid_raster, sentinel_raster]:
        raster.close()

#### EXPORT CLOUD-OPTIMIZED GEOTIFF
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
print('Converting to cloud-optimized geotiff...')
start_time = time.time()
cog_ds = gdal.Translate(image_output, merged_intermediate, options=cog_options)
cog_ds = None
end_timing(start_time)

# Remove intermediate datasets
if os.path.exists(merged_intermediate):
    os.remove(merged_intermediate)

# Upload post-processed raster to GCS
start_time = time.time()
print('Uploading cloud-optimized geotiff to Google Cloud...')
upload_to_gcs(image_output, final_gcs_output, storage_client)
end_timing(start_time)
