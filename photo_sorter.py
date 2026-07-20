# photo_sorter.py - Core logic for photo sorting, date extraction, geocoding, and repairs
import os
import shutil
from pathlib import Path
from datetime import datetime, timedelta
from collections import deque
from typing import List, Dict, Tuple, Optional
import re
import unicodedata
from PIL import Image
from PIL.ExifTags import TAGS, GPSTAGS
import requests
import json
from dataclasses import dataclass
import config
import sys
import time
from concurrent.futures import ProcessPoolExecutor, as_completed
import multiprocessing

# Enable HEIC support in PIL
try:
    import pillow_heif
    pillow_heif.register_heif_opener()
except ImportError:
    print("Warning: pillow-heif not installed. HEIC files cannot be converted to JPEG.")
    print("Install with: pip install pillow-heif")
    sys.exit()

# Face recognition
try:
    import face_recognition
except ImportError:
    print("Warning: face_recognition not installed. Face recognition features will not work.")
    print("Install with: pip install face_recognition")
    face_recognition = None

@dataclass
class FileInfo:
    basename: str
    path: str
    _size: Optional[int] = None

    @property
    def size(self) -> int:
        if self._size is None:
            self._size = os.path.getsize(self.path)
        return self._size

    @property
    def key(self) -> str:
        return f"{self.basename.upper()}:{self.size}"

# Allowed extensions for photos/videos
ALLOWED_EXTS = {'.jpg', '.wmv', '.avi', '.mp4', '.3gp', '.asf', '.mpg', '.mov', '.heic', '.png'}

def has_allowed_ext(filename: str) -> bool:
    return Path(filename).suffix.lower() in ALLOWED_EXTS


def set_file_timestamp_if_different(path: str, target_date: datetime, threshold_seconds: float = 1.0) -> bool:
    try:
        target_ts = target_date.timestamp()
        current_ts = os.path.getmtime(path)
        if abs(current_ts - target_ts) > threshold_seconds:
            os.utime(path, (target_ts, target_ts))
            return True
    except Exception as e:
        print(f"Failed to update timestamps for {path}: {e}")
    return False


def get_date_photo_taken(filename: str) -> datetime:
    """Extract date taken from EXIF metadata (JPG, PNG, MOV, HEIC). Falls back to file mod time."""
    filename_lower = filename.lower()
    
    # Try MetadataExtractor equivalent with PIL
    #  [f for f in exifdata]
    #  [34853, 296, 34665, 271, 272, 305, 274, 306, 282, 283, 316]
    #  [TAGS.get(f,f) for f in exifdata]
    #  ['GPSInfo', 'ResolutionUnit', 'ExifOffset', 'Make', 'Model', 'Software', 'Orientation', 'DateTime', 'XResolution', 'YResolution', 'HostComputer']
    #  exifdata.get(306)
    #  '2026:01:03 00:20:03'
    try:
        with Image.open(filename) as img:
            exifdata = img.getexif()
            if exifdata:
                for tag_id in exifdata:
                    tag = TAGS.get(tag_id, tag_id)
                    #'DateTime' appears to work well for me
                    for date_tag in ['DateTimeOriginal', 'DateTime', 'CreationDate', 'DateTimeDigitized']:
                        if tag == date_tag:
                            date_str = exifdata.get(tag_id).replace(':', '-', 2)
                            return datetime.strptime(date_str, '%Y-%m-%d %H:%M:%S') #.date()
    except Exception:
        pass

    # Fallback to file modification time
    return datetime.fromtimestamp(os.path.getmtime(filename)) #.date()

def save_heic_as_jpg(src_path: str, dest_path: str, quality: int = 92) -> None:
    """Convert a HEIC image to JPEG using PIL while preserving metadata."""
    with Image.open(src_path) as img:
        exif_bytes = None
        try:
            if 'exif' in img.info:
                exif_bytes = img.info['exif']
            else:
                exif_obj = img.getexif()
                if exif_obj:
                    exif_bytes = exif_obj.tobytes()
        except Exception:
            exif_bytes = None

        icc_profile = img.info.get('icc_profile')
        xmp_data = img.info.get('xmp') or img.info.get('XML:com.adobe.xmp')

        if img.mode in ('RGBA', 'LA', 'P'):
            img = img.convert('RGB')

        save_kwargs = {'quality': quality}
        if exif_bytes:
            save_kwargs['exif'] = exif_bytes
        if icc_profile:
            save_kwargs['icc_profile'] = icc_profile
        if xmp_data:
            save_kwargs['xmp'] = xmp_data

        img.save(dest_path, 'JPEG', **save_kwargs)

def get_gps_info(exif) -> Tuple[float, float]:
    """Extract GPS lat/lng from EXIF."""
    gps_data = None

    if isinstance(exif, dict):
        gps_data = exif.get(34853)
    else:
        #if 34853 in exif:
        #    gps_data = exif[34853]
        #elif 
        if hasattr(exif, 'get_ifd'):
            try:
                gps_data = exif.get_ifd(34853)
            except Exception:
                gps_data = None

    if gps_data is None:
        return None, None

    if not isinstance(gps_data, dict):
        try:
            gps_data = dict(gps_data)
        except Exception:
            return None, None

    gps = {}
    for key, value in gps_data.items():
        decoded = GPSTAGS.get(key, str(key))
        gps[decoded] = value

    lat = gps.get('GPSLatitude', (0, 0, 0))
    lat_ref = gps.get('GPSLatitudeRef', 'N')
    lon = gps.get('GPSLongitude', (0, 0, 0))
    lon_ref = gps.get('GPSLongitudeRef', 'E')

    def convert_to_degrees(value: tuple) -> float:
        d, m, s = value
        return float(d) + float(m)/60 + float(s)/3600

    lat_deg = convert_to_degrees(lat)
    lon_deg = convert_to_degrees(lon)

    if lat_ref == 'S':
        lat_deg = -lat_deg
    if lon_ref == 'W':
        lon_deg = -lon_deg

    return lat_deg, lon_deg



def get_address_photo_taken(filename: str) -> str:
    """Get reverse geocoded address from photo GPS data using OpenStreetMap Nominatim."""
    try:
        with Image.open(filename) as img:
            exifdata = img.getexif()
            if not exifdata:
                return ""
            lat, lng = get_gps_info(exifdata)
            if lat is None or lng is None:
                return ""
    except Exception as ex:
        print(f"Failed to extract GPS from {filename}: {ex}")
        return ""

    # Round to ~1km precision for caching
    lat_rounded = round(lat, 2)
    lng_rounded = round(lng, 2)
    if (lat_rounded == 0 or lng_rounded == 0):
        return ""
    # Check cache first
    cached_result = check_geocache(lat_rounded, lng_rounded)
    if cached_result is not None:
        try:
            data = json.loads(cached_result)
            return _extract_cached_address(data)
        except Exception as e:
            print(f"Failed to parse cached geocache response: {e}")
            # fall through to live request
    
    # OpenStreetMap Nominatim API call
    lod = 15 # 10 is city level, 15 is street level, 16+ gives street names
    #e.g. at 16 we get roads. https://nominatim.openstreetmap.org/reverse?format=json&lat=35.169241666666665&lon=-106.36746944444444&zoom=16&addressdetails=1
    url = f"https://nominatim.openstreetmap.org/reverse?format=json&lat={lat}&lon={lng}&zoom=16&addressdetails=1"
    try:
        response = requests.get(url, headers={'User-Agent': 'PhotoSorter/1.0'})
        if response.status_code != 200:
            raise Exception(f"Geocoding HTTP {response.status_code}: {response.text}")
        data = response.json()
        location = _extract_cached_address(data)
        if location:
            cache_geolocation(lat_rounded, lng_rounded, json.dumps(data, separators=(',', ':'), ensure_ascii=False))
            return location
        
        # Rate limit: 1 request per second
        time.sleep(1)
    
    except Exception as e:
        print(f"Geocoding failed for {filename}: {e}")
        # Still sleep on error to avoid hammering
        #time.sleep(2)
        #return ""
        raise Exception(f"Geocoding failed for {filename}: {e}")

def _extract_cached_address(data: dict) -> str:
    """Extract a sanitized address string from reverse geocoder response data."""
    if 'address' not in data:
        return ""

    address = data['address']
    location_parts = []
    if data.get('name'):
        location_parts.append(data.get('name').split(';')[-1])

    village_town1 = (
        address.get('village') or address.get('town')
        or address.get('suburb') or address.get('city_district')
    )
    if village_town1:
        location_parts.append(village_town1)

    village_town2 = (
        address.get('city') or address.get('state') or address.get('county')
        or address.get('municipality') or address.get('country')
        or address.get('road')
    )
    if village_town2:
        location_parts.append(village_town2)

    country = address.get('country', '').replace('Éire / Ireland', '')
    if country:
        location_parts.append(country)

    if not location_parts:
        return ""

    location = ' '.join(location_parts)
    return _sanitize_folder_name(location)


def _sanitize_folder_name(name: str) -> str:
    """Convert a geocoded name into a filesystem-safe ASCII folder name."""
    if not name:
        return ""

    normalized = unicodedata.normalize('NFKD', name)
    ascii_name = normalized.encode('ascii', 'ignore').decode('ascii')

    # Remove filesystem-illegal characters, including backslash and slash
    for illegal in ['\\', '/', ':', '*', '?', '"', '<', '>', '|', '+']:
        ascii_name = ascii_name.replace(illegal, ' ')
    ascii_name = re.sub(r'[\x00-\x1f\x7f]', ' ', ascii_name)

    ascii_name = re.sub(r'\s+', ' ', ascii_name).strip()
    ascii_name = ascii_name.rstrip('. ').lstrip(' .')

    return ascii_name


def check_geocache(lat: float, lng: float) -> str:
    """Check geocache file for cached location."""
    try:
        with open(config.geocache_file, 'r', encoding='utf-8') as f:
            for line in f:
                if line.strip():
                    parts = line.strip().split('|', 2)
                    if len(parts) == 3:
                        cached_lng, cached_lat, response_json = parts
                        if abs(float(cached_lat) - lat) < 0.01 and abs(float(cached_lng) - lng) < 0.01:
                            return response_json
    except FileNotFoundError:
        pass
    except Exception as e:
        print(f"Error reading geocache: {e}")
    return None

def cache_geolocation(lat: float, lng: float, response_json: str):
    """Cache full geocoder JSON response to file."""
    try:
        with open(config.geocache_file, 'a', encoding='utf-8') as f:
            f.write(f"{lng}|{lat}|{response_json}\n")
    except Exception as e:
        print(f"Error writing to geocache: {e}")

def priocess_heic_files(src_path: str, dest_path: str, quality: int = 92) -> None:
    """Convert HEIC files to JPEG in dest_path, preserving date taken."""
    for root, _, files in os.walk(src_path):
        for filename in files:
            if filename.lower().endswith('.heic'):
                full_src = os.path.join(root, filename)
                date_taken = get_date_photo_taken(full_src)
                new_filename = f"{Path(filename).stem}.jpg"
                dest_file = os.path.join(dest_path, new_filename)

                # Handle duplicates by appending (1), (2), etc.
                counter = 1
                while os.path.exists(dest_file):
                    dest_file = os.path.join(dest_path, f"{Path(filename).stem} ({counter}).jpg")
                    counter += 1

                save_heic_as_jpg(full_src, dest_file, quality=quality)

                # Update timestamps on the new JPEG
                set_file_timestamp_if_different(dest_file, date_taken)


def process_files(src_path: str, dest_path: str, move: bool = True, reversegeocode_var: bool = True) -> Tuple[int, int]:
    try:
        """Main sorting logic: BFS through dirs, extract date/geo, organize into year/date folders."""
        print("Processing files from: " + src_path)
        os.makedirs(dest_path, exist_ok=True)
        n_copied, n_processed = 0, 0
        queue = deque([src_path])

        while queue:
            src_dir = queue.popleft()
            queue.extend(os.path.join(src_dir, x) for x in os.listdir(src_dir) if os.path.isdir(os.path.join(src_dir, x)))

            files = [f for f in os.listdir(src_dir) if os.path.isfile(os.path.join(src_dir, f))]
            for filename in files:
                full_src = os.path.join(src_dir, filename)
                n_processed += 1

                #if filename.lower().endswith('.aae'):
                #    continue

                date_taken = get_date_photo_taken(full_src)

                # optional - convert HEIC to JPEG before processing
                if reversegeocode_var == False:
                    date_address_folder = f"{date_taken:%Y}\\{date_taken:%Y-%m-%d}"
                elif not has_allowed_ext(full_src):
                    date_address_folder = "other"
                else:
                    addr = get_address_photo_taken(full_src)
                    if addr:
                        addr = " "+ addr
                    date_address_folder = f"{date_taken:%Y}\\{date_taken:%Y-%m-%d}{addr}"

                new_dir = os.path.join(dest_path, date_address_folder)
                os.makedirs(new_dir, exist_ok=True)
                dest_file = moveOrCopy(move, full_src, date_taken, new_dir, filename)

                if n_processed % 100 == 0:
                    print(f"Processed: {n_processed}, Copied: {n_copied}")

                # Handle associated .AAE files
                aae_src = os.path.splitext(full_src)[0] + '.AAE'
                if os.path.exists(aae_src):
                    aae_dest = os.path.splitext(dest_file)[0] + '.AAE'
                    if move:
                        shutil.move(aae_src, aae_dest)
                    else:
                        shutil.copy2(aae_src, aae_dest)

                n_copied += 1
    except Exception as e:
        print(f"Error processing files: {e}")
        if "Error 429 Too many requests" in str(e):
            raise Exception("Rev geocoding Rate limit exceeded. stop.") from e

    print("Completed task. Total processed: " + str(n_processed) + ", total copied/moved: " + str(n_copied))
    return n_copied, n_processed

def moveOrCopy(move: bool, full_src: str, date_taken: datetime, dest_dir: str, filename: str) -> str:
    """Move or copy a file to dest_dir, handling duplicates by appending (1), (2), etc."""
    dest_file = os.path.join(dest_dir, filename)
    extension = Path(filename).suffix.lower()

    # Check if file already exists - if so, compare size and date to detect duplicates
    if os.path.exists(dest_file):
        src_size = os.path.getsize(full_src)
        dest_size = os.path.getsize(dest_file)
        dest_date_taken = get_date_photo_taken(dest_file)

        # If size and date match, assume it's the same file - delete source and return existing
        if src_size == dest_size and date_taken.date() == dest_date_taken.date():
            try:
                os.remove(full_src)
                print(f"Duplicate detected, removed source: {full_src}")
            except Exception as e:
                print(f"Failed to remove duplicate {full_src}: {e}")
            return dest_file

    # File doesn't exist or is different, handle as normal duplicate with numbering
    counter = 1
    while os.path.exists(dest_file):
        dest_file = os.path.join(dest_dir, f"{Path(filename).stem} ({counter}){extension}")
        counter += 1

    if move:
        shutil.move(full_src, dest_file)
    else:
        shutil.copy2(full_src, dest_file)

    if date_taken:
        if set_file_timestamp_if_different(dest_file, date_taken):
            print(f"Updated timestamp for: {dest_file}")

    print("Written: " + dest_file)
    return dest_file

def repair_comments(src_path: str, dest_path: str) -> None:
    """Repair folder comments by copying from source date folders to destination."""
    date_len = len("2005-01-01")
    comments = {}

    # Collect comments from source
    queue = deque([src_path])
    while queue:
        path = queue.popleft()
        queue.extend(p for p in os.listdir(path) if os.path.isdir(os.path.join(path, p)))
        folder_name = os.path.basename(path)
        if len(folder_name) > date_len and folder_name[4] == '-' and folder_name[7] == '-':
            date_part = folder_name[:date_len]
            comment = folder_name[date_len:].strip().replace(' - ', '')
            comments[date_part] = comment

    # Apply to destination
    queue = deque([dest_path])
    while queue:
        path = queue.popleft()
        queue.extend(p for p in os.listdir(path) if os.path.isdir(os.path.join(path, p)))
        folder_name = os.path.basename(path)
        if len(folder_name) >= date_len and folder_name[4] == '-' and folder_name[7] == '-':
            date_part = folder_name.split()[0]  # Preserve (1) etc.
            if date_part in comments:
                new_name = os.path.join(os.path.dirname(path), f"{date_part} {comments[date_part]}")
                try:
                    os.rename(path, new_name)
                except Exception as e:
                    print(f"Failed to rename {path}: {e}")

def geo_label_folders(root_path: str) -> None:
    """Add geo-address comments to date folders by looking up each photo individually."""
    date_len = len("2005-01-01")
    queue = deque([root_path])
    
    while queue:
        path = queue.popleft()
        queue.extend(p for p in os.listdir(path) if os.path.isdir(os.path.join(path, p)))
        
        folder_name = os.path.basename(path)
        if len(folder_name) >= date_len and folder_name[4] == '-' and folder_name[7] == '-':
            # Get all photos in this folder
            photos = [f for f in os.listdir(path) if has_allowed_ext(f)]
            
            if photos:
                # Group photos by location
                location_groups = {}
                
                for photo in photos:
                    photo_path = os.path.join(path, photo)
                    addr = get_address_photo_taken(photo_path)
                    
                    if addr:
                        if addr not in location_groups:
                            location_groups[addr] = []
                        location_groups[addr].append(photo)
                    else:
                        # Photos without location info stay in original folder
                        if 'unknown' not in location_groups:
                            location_groups['unknown'] = []
                        location_groups['unknown'].append(photo)
                
                # Create subfolders for each location (except if only one location)
                if len(location_groups) > 1:
                    for location, photo_list in location_groups.items():
                        if location == 'unknown':
                            continue  # Keep unknown photos in original folder
                        
                        # Create location subfolder
                        location_folder = f"{folder_name} {location}"
                        location_path = os.path.join(path, location_folder)
                        os.makedirs(location_path, exist_ok=True)
                        
                        # Move photos to location folder
                        for photo in photo_list:
                            src = os.path.join(path, photo)
                            dst = os.path.join(location_path, photo)
                            try:
                                shutil.move(src, dst)
                            except Exception as e:
                                print(f"Failed to move {src} to {dst}: {e}")
                        
                        print(f"Created location folder: {location_folder} with {len(photo_list)} photos")

def repair_filenames(root_path: str) -> None:
    """Remove (1), (2) suffixes from filenames."""
    for root, _, files in os.walk(root_path):
        for filename in files:
            if filename.endswith('(1)') or filename.endswith('(2)'):
                name_without_ext, ext = os.path.splitext(filename)
                new_name = name_without_ext.rstrip(' (1)(2)').rstrip() + ext
                old_path = os.path.join(root, filename)
                new_path = os.path.join(root, new_name)
                if not os.path.exists(new_path):
                    try:
                        os.rename(old_path, new_path)
                    except Exception as e:
                        print(f"Failed to rename {old_path}: {e}")

def convert_heic_to_jpg(input_path: str, heic_output_path: str) -> int:
    """Walk input_path, convert .heic files to .jpg in place, move originals to heic_output_path.
    Update timestamps for all allowed file types."""
    converted_count = 0
    for root, dirs, files in os.walk(input_path):
        # Get relative path from input
        rel_path = os.path.relpath(root, input_path)
        
        for filename in files:
            full_src = os.path.join(root, filename)
            
            # Process HEIC files
            if Path(filename).suffix.lower() == '.heic':
                try:
                    date_taken = get_date_photo_taken(full_src)
                    
                    # Compute HEIC destination
                    heic_dest_dir = os.path.join(heic_output_path, rel_path)
                    os.makedirs(heic_dest_dir, exist_ok=True)
                    heic_dest = os.path.join(heic_dest_dir, filename)
                    
                    # Handle duplicates for HEIC
                    counter = 1
                    while os.path.exists(heic_dest):
                        heic_dest = os.path.join(heic_dest_dir, f"{Path(filename).stem} ({counter}).heic")
                        counter += 1
                    
                    # Convert to JPG in the original location
                    jpg_filename = f"{Path(filename).stem}.jpg"
                    jpg_dest = os.path.join(root, jpg_filename)
                    
                    # Handle duplicates for JPG
                    counter = 1
                    while os.path.exists(jpg_dest):
                        jpg_dest = os.path.join(root, f"{Path(filename).stem} ({counter}).jpg")
                        counter += 1
                    
                    save_heic_as_jpg(full_src, jpg_dest, quality=config.jpg_quality)
                    if set_file_timestamp_if_different(jpg_dest, date_taken):
                        print(f"Updated timestamp for: {jpg_dest}")
                    
                    # Move HEIC to output folder
                    shutil.move(full_src, heic_dest)
                    set_file_timestamp_if_different(heic_dest, date_taken)
                    
                    # Handle AAE files
                    aae_src = os.path.splitext(full_src)[0] + '.AAE'
                    if os.path.exists(aae_src):
                        aae_dest = os.path.splitext(heic_dest)[0] + '.AAE'
                        shutil.move(aae_src, aae_dest)
                    
                    converted_count += 1
                    print(f"Processed HEIC: {full_src}")
                    
                except Exception as e:
                    print(f"Failed to process HEIC {full_src}: {e}")
            
            # Update timestamps for all allowed file types
            elif has_allowed_ext(filename):
                try:
                    date_taken = get_date_photo_taken(full_src)
                    set_file_timestamp_if_different(full_src, date_taken)
                    #os.utime(full_src, (date_taken.timestamp(), date_taken.timestamp()))
                    #print(f"Updated timestamp for: {filename}")
                except Exception as e:
                    print(f"Failed to update timestamp for {full_src}: {e}")
    
    return converted_count

def get_date_photo_timestamp(src_file: str) -> datetime:
    """Get a timestamp for dedupe key generation using the file's modification time."""
    return datetime.fromtimestamp(os.path.getmtime(src_file))


def dedup_key_for_file(src_file: str) -> str:
    stem = Path(src_file).stem
    date_taken = get_date_photo_timestamp(src_file)
    #if want use EXIF - date_taken = get_date_photo_taken(src_file)
    date_key = date_taken.strftime('%Y-%m-%d %H:%M:%S')
    return f"{stem.upper()}|{date_key}"


def deduplicate(existing_tree: str, new_tree: str, duplicate_target: str) -> None:
    #existing_tree: the main repository for the images
    #new_tree: the images we wish to import
    #duplicate_target: send any duplicates to this folder - keeping folders intact
    """Scan new_tree and move files that match existing_tree to duplicate_target.

    Duplicates are determined by filename without extension and EXIF date taken.
    The existing archive tree is scanned first and must not be modified. Any file
    in new_tree that matches an existing file is moved to duplicate_target with the
    same relative path from new_tree.
    """
    existing_tree = os.path.abspath(existing_tree)
    new_tree = os.path.abspath(new_tree)
    duplicate_target = os.path.abspath(duplicate_target)

    if not os.path.isdir(existing_tree):
        raise FileNotFoundError(f"Existing archive tree not found: {existing_tree}")
    if not os.path.isdir(new_tree):
        raise FileNotFoundError(f"New images tree not found: {new_tree}")
    if os.path.commonpath([new_tree, duplicate_target]) == duplicate_target:
        raise ValueError("Duplicate target folder must not be inside the new images tree.")
    if os.path.commonpath([existing_tree, duplicate_target]) == duplicate_target:
        raise ValueError("Duplicate target folder must not be inside the existing archive tree.")

    os.makedirs(duplicate_target, exist_ok=True)

    seen = {}
    files_scanned = 0
    duplicates_moved = 0
    folders_scanned = 0

    print(f"Building duplicate index from existing archive tree: {existing_tree}")
    for root, dirs, files in os.walk(existing_tree):
        root_abs = os.path.abspath(root)
        if os.path.commonpath([root_abs, duplicate_target]) == duplicate_target:
            dirs[:] = []
            continue

        for filename in files:
            src_file = os.path.join(root, filename)
            try:
                key = dedup_key_for_file(src_file)
            except Exception:
                continue
            if key in seen:
                #ooh - a duplcate in the source tree
                rel_path = os.path.relpath(src_file, new_tree)
                dest_file = os.path.join(duplicate_target, rel_path)
                os.makedirs(os.path.dirname(dest_file), exist_ok=True)

                if os.path.exists(dest_file):
                    base = Path(dest_file).stem
                    ext = Path(dest_file).suffix
                    counter = 1
                    while os.path.exists(dest_file):
                        dest_file = os.path.join(os.path.dirname(dest_file), f"{base} ({counter}){ext}")
                        counter += 1

                shutil.move(src_file, dest_file)
                duplicates_moved += 1
                print(f"Moved Source duplicate: {src_file} -> {dest_file}")

            else:
                seen[key] = src_file

    print(f"Existing index contains {len(seen)} unique image keys.")

    for root, dirs, files in os.walk(new_tree):
        root_abs = os.path.abspath(root)
        if os.path.commonpath([root_abs, duplicate_target]) == duplicate_target:
            dirs[:] = []
            continue

        folders_scanned += 1
        for filename in files:
            src_file = os.path.join(root, filename)
            try:
                key = dedup_key_for_file(src_file)
            except Exception as e:
                print(f"Skipping file during dedup key extraction: {src_file} ({e})")
                continue

            files_scanned += 1
            if src_file == seen[key]:
                #skip checking if its they are both exact same file
                pass
            else:
                if key in seen:
                    rel_path = os.path.relpath(src_file, new_tree)
                    dest_file = os.path.join(duplicate_target, rel_path)
                    os.makedirs(os.path.dirname(dest_file), exist_ok=True)

                    if os.path.exists(dest_file):
                        base = Path(dest_file).stem
                        ext = Path(dest_file).suffix
                        counter = 1
                        while os.path.exists(dest_file):
                            dest_file = os.path.join(os.path.dirname(dest_file), f"{base} ({counter}){ext}")
                            counter += 1

                    shutil.move(src_file, dest_file)
                    duplicates_moved += 1
                    print(f"Moved duplicate: {src_file} -> {dest_file}")

            if files_scanned % 200 == 0:
                print(f"Scanned {files_scanned} files in {folders_scanned} folders; duplicates moved: {duplicates_moved}")

    print(f"Dedup complete. Scanned {files_scanned} files in {folders_scanned} folders; duplicates moved: {duplicates_moved}.")


def remove_empty_folders(source_folder: str, target_folder: str) -> None:
    """Move empty folders from source_folder to target_folder, preserving structure.

    A folder is considered empty only when it contains no files and no subfolders
    that contain files. Folders are processed bottom-up so parent folders become
    eligible after empty children have been moved.
    """
    source_folder = os.path.abspath(source_folder)
    target_folder = os.path.abspath(target_folder)

    if not os.path.isdir(source_folder):
        raise FileNotFoundError(f"Source folder not found: {source_folder}")

    if os.path.commonpath([target_folder, source_folder]) == source_folder:
        raise ValueError("Target folder must not be inside the source folder.")

    os.makedirs(target_folder, exist_ok=True)

    folders_scanned = 0
    folders_moved = 0

    for root, dirs, files in os.walk(source_folder, topdown=False):
        root_abs = os.path.abspath(root)

        if os.path.commonpath([root_abs, target_folder]) == target_folder:
            continue

        if root_abs == source_folder:
            continue

        folders_scanned += 1

        try:
            if os.listdir(root_abs):
                continue
        except FileNotFoundError:
            continue

        rel_path = os.path.relpath(root_abs, source_folder)
        dest_dir = os.path.join(target_folder, rel_path)

        if os.path.exists(dest_dir):
            base = os.path.basename(root_abs)
            parent = os.path.dirname(dest_dir)
            counter = 1
            candidate = dest_dir
            while os.path.exists(candidate):
                candidate = os.path.join(parent, f"{base} ({counter})")
                counter += 1
            dest_dir = candidate

        os.makedirs(os.path.dirname(dest_dir), exist_ok=True)
        shutil.move(root_abs, dest_dir)
        folders_moved += 1
        print(f"Moved empty folder: {root_abs} -> {dest_dir}")

    print(f"Remove empty folders complete. Scanned {folders_scanned} folders; moved {folders_moved} empty folders.")

# Face recognition functions
def load_known_faces():
    """Load known faces from the face_recognition_folder."""
    if face_recognition is None:
        print("face_recognition not available")
        return {}
    print("Loading known faces from: " + config.face_recognition_folder)
    known_faces = {}
    face_folder = config.face_recognition_folder
    if not os.path.exists(face_folder):
        print(f"Face recognition folder not found: {face_folder}")
        return {}
    
    for person_folder in os.listdir(face_folder):
        person_path = os.path.join(face_folder, person_folder)
        if os.path.isdir(person_path):
            encodings = []
            for file in os.listdir(person_path):
                if file.lower().endswith(('.jpg', '.jpeg', '.png')):
                    image_path = os.path.join(person_path, file)
                    try:
                        image = face_recognition.load_image_file(image_path)
                        face_encodings = face_recognition.face_encodings(image)
                        encodings.extend(face_encodings)
                    except Exception as e:
                        print(f"Error loading face from {image_path}: {e}")
            if encodings:
                known_faces[person_folder] = encodings
            print(f"Loaded {len(encodings)} encodings for {person_folder}")
    print("Loaded known faces: " + ", ".join(known_faces.keys()))
    return known_faces

def recognize_faces_in_image(image_path, known_faces):
    """Return list of recognized names in the image."""
    if face_recognition is None:
        return []
    
    try:
        image = face_recognition.load_image_file(image_path)
        face_encodings = face_recognition.face_encodings(image)
        names = []
        for encoding in face_encodings:
            matches = face_recognition.compare_faces([enc for encs in known_faces.values() for enc in encs], encoding)
            if True in matches:
                # Find the name
                idx = matches.index(True)
                cumulative = 0
                for name, encs in known_faces.items():
                    if idx < cumulative + len(encs):
                        names.append(name)
                        break
                    cumulative += len(encs)
        return list(set(names))  # unique
    except Exception as e:
        print(f"Error recognizing faces in {image_path}: {e}")
        return []

def process_face_recognition(source_folder):
    """Process year/day folders in source_folder for face recognition and rename with [names]."""
    known_faces = load_known_faces()
    if not known_faces:
        print("No known faces loaded")
        return 0, 0

    # Collect all day folders to process
    day_folders_to_process = []
    for year_name in sorted(os.listdir(source_folder)):
        year_path = os.path.join(source_folder, year_name)
        if not os.path.isdir(year_path):
            continue
        for day_folder in sorted(os.listdir(year_path)):
            day_path = os.path.join(year_path, day_folder)
            if os.path.isdir(day_path):
                day_folders_to_process.append((year_path, day_folder, day_path))

    processed_folders = 0
    matched_folders = 0

    # Use ProcessPoolExecutor to process folders in parallel
    num_workers = max(1, multiprocessing.cpu_count() - 1)
    print(f"Starting face recognition with {num_workers} parallel workers...")

    with ProcessPoolExecutor(max_workers=num_workers) as executor:
        futures = {
            executor.submit(_process_day_folder_worker, day_path, known_faces): (year_path, day_folder)
            for year_path, day_folder, day_path in day_folders_to_process
        }

        for future in as_completed(futures):
            year_path, day_folder = futures[future]
            day_path = os.path.join(year_path, day_folder)
            try:
                unique_names, found_matches = future.result()
                if found_matches:
                    matched_folders += 1

                names_str = ', '.join(sorted(unique_names))
                base_name = re.sub(r'\s*\[.*\]$', '', day_folder)
                new_name = f"{base_name} [{names_str}]" if names_str else base_name
                new_path = os.path.join(year_path, new_name)

                if new_path != day_path:
                    try:
                        os.rename(day_path, new_path)
                        print(f"Renamed to: {new_name}")
                    except Exception as e:
                        print(f"Failed to rename {day_path}: {e}")
                processed_folders += 1
            except Exception as e:
                print(f"Error processing {day_path}: {e}")
                processed_folders += 1

    print(f"Face recognition processed {processed_folders} folders, {matched_folders} matches")
    return processed_folders, matched_folders

def _process_day_folder_worker(day_path, known_faces):
    """Worker function to process a single day folder (runs in separate process)."""
    print(f"Processing folder: {day_path}")
    unique_names = set()
    found_matches = False

    for file in os.listdir(day_path):
        if has_allowed_ext(file):
            image_path = os.path.join(day_path, file)
            names = recognize_faces_in_image(image_path, known_faces)
            if names:
                unique_names.update(names)
                found_matches = True

    return unique_names, found_matches