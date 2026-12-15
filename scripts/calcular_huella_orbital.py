#!/usr/bin/env python3
"""INT005.4: geometric search envelopes, not recovered camera attitude."""
import argparse
import json
from pathlib import Path
import math
import numpy as np
from PIL import Image, ExifTags
from pyproj import CRS, Transformer, Geod

GEO = CRS.from_epsg(4979)
ECEF = CRS.from_epsg(4978)
TO_GEO = Transformer.from_crs(ECEF, GEO, always_xy=True)
TO_ECEF = Transformer.from_crs(GEO, ECEF, always_xy=True)
GEOD = Geod(ellps='WGS84')
A = GEO.ellipsoid.semi_major_metre
B = GEO.ellipsoid.semi_minor_metre
AXES = np.array([A, A, B])


def camera(path):
    with Image.open(path) as im:
        w, h = im.size
        ex = im.getexif()
        raw = dict(ex)
        raw.update(ex.get_ifd(34665))
    d = {ExifTags.TAGS.get(k, k): v for k, v in raw.items()}
    if int(d.get('Orientation', 1)) != 1:
        raise ValueError(f'{path}: orientation != 1; pixel geometry needs review')
    unit = {2: 25.4, 3: 10.0, 4: 1.0, 5: 0.001}.get(int(d['FocalPlaneResolutionUnit']))
    if unit is None:
        raise ValueError('Unknown focal-plane resolution unit')
    f = float(d['FocalLength'])
    sw = w * unit / float(d['FocalPlaneXResolution'])
    sh = h * unit / float(d['FocalPlaneYResolution'])
    if not all(math.isfinite(x) and x > 0 for x in (f, sw, sh)):
        raise ValueError('Invalid camera geometry')
    return dict(width_px=w, height_px=h, focal_mm=f, sensor_width_mm=sw,
                sensor_height_mm=sh, model=str(d.get('Model', 'unknown')))


def intersect(p, d):
    d = np.asarray(d, float)
    q = p / AXES
    v = d / AXES
    aa = np.sum(v*v, axis=-1)
    bb = np.sum(q*v, axis=-1)
    cc = np.dot(q,q)-1
    delta = bb*bb-aa*cc
    if np.any(delta < 0) or np.any(bb >= 0) or cc <= 0:
        raise ValueError('Ray does not intersect forward WGS84 surface')
    t = cc / (-bb + np.sqrt(delta))
    if np.any(t <= 0):
        raise ValueError('Invalid forward ray intersection')
    xyz = p + t[..., None]*d
    lon, lat, height = TO_GEO.transform(xyz[...,0], xyz[...,1], xyz[...,2])
    if np.max(np.abs(height)) > 0.01:
        raise ValueError('Intersection surface residual exceeds 1 cm')
    return np.stack((lon, lat), axis=-1)


def polygon(coords):
    coords = np.asarray(coords, float)
    if np.ptp(coords[:,0]) > 180:
        raise ValueError('Antimeridian: requires split geometry (not implemented)')
    # RFC 7946 exterior ring counterclockwise in lon/lat.
    x, y = coords.T
    area2 = np.sum(x*np.roll(y,-1)-y*np.roll(x,-1))
    if area2 < 0:
        coords = coords[::-1]
    ring = np.vstack((coords, coords[0])).tolist()
    return {'type':'Polygon', 'coordinates':[ring]}


def solve(name, meta, cam, tilt=30.0):
    p = np.asarray(meta['ecef_m'], float)
    if p.shape != (3,) or not np.isfinite(p).all():
        raise ValueError('Invalid ECEF vector')
    lon, lat, alt = TO_GEO.transform(*p)
    lam, phi = np.radians([lon,lat])
    east = np.array([-np.sin(lam),np.cos(lam),0.0])
    north = np.array([-np.sin(phi)*np.cos(lam),-np.sin(phi)*np.sin(lam),np.cos(phi)])
    up = np.array([np.cos(phi)*np.cos(lam),np.cos(phi)*np.sin(lam),np.sin(phi)])
    f = cam['focal_mm']; u = cam['sensor_width_mm']/(2*f); v = cam['sensor_height_mm']/(2*f)
    half_diag = math.atan(math.hypot(u,v))
    az = np.radians(np.arange(0,360,0.5))
    radial = np.cos(az)[:,None]*north + np.sin(az)[:,None]*east
    def cone(angle):
        return intersect(p, -np.cos(angle)*up + np.sin(angle)*radial)
    center = cone(math.radians(tilt))
    envelope = cone(math.radians(tilt)+half_diag)
    # Four corner rays: nadir and one illustrative roll (north at image top).
    nadir_rect = intersect(p, np.array([-up+x*east+y*north for x,y in [(-u,-v),(u,-v),(u,v),(-u,v)]]))
    def radius(coords):
        _,_,dist = GEOD.inv(np.full(len(coords),lon),np.full(len(coords),lat),coords[:,0],coords[:,1])
        return float(np.max(dist)/1000)
    def bbox(coords):
        return [float(coords[:,0].min()), float(coords[:,1].min()), float(coords[:,0].max()), float(coords[:,1].max())]
    features = []
    def add(kind, geom):
        features.append({'type':'Feature','properties':{'photo':name,'kind':kind,'assumed_max_tilt_deg':tilt},'geometry':geom})
    add('subsatellite_point', {'type':'Point','coordinates':[lon,lat]})
    add('nadir_footprint_illustrative_roll_zero', polygon(nadir_rect))
    add('possible_camera_centers', polygon(center))
    add('possible_image_pixels', polygon(envelope))
    result = {
        'capture_utc': meta['capture_utc'],
        'camera': cam,
        'subsatellite_lon_lat': [lon,lat],
        'ellipsoidal_altitude_km': alt/1000,
        'fov_horizontal_deg': math.degrees(2*math.atan(u)),
        'fov_vertical_deg': math.degrees(2*math.atan(v)),
        'fov_diagonal_deg': math.degrees(2*half_diag),
        'nadir_footprint_approx_km': [2*u*alt/1000,2*v*alt/1000],
        'nadir_gsd_approx_m': [2*u*alt/cam['width_px'],2*v*alt/cam['height_px']],
        'assumed_max_camera_tilt_deg': tilt,
        'camera_center_max_radius_km': radius(center),
        'image_envelope_max_radius_km': radius(envelope),
        'center_search_bbox_wsen': bbox(center),
        'image_envelope_bbox_wsen': bbox(envelope),
    }
    # Evaluation only; never used in construction of the search region.
    validation = {}
    if 'nasa_center_lon_lat' in meta:
        cl, ct = meta['nasa_center_lon_lat']
        g = np.array(TO_ECEF.transform(cl,ct,0.0))
        ray = g-p
        inferred_tilt = math.degrees(math.acos(np.clip(np.dot(ray,-up)/np.linalg.norm(ray),-1,1)))
        validation = {'nasa_approximate_center_lon_lat':[cl,ct], 'inferred_tilt_to_approximate_center_deg':inferred_tilt,
                      'within_assumed_center_cone':inferred_tilt <= tilt}
    return result, features, validation


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--positions', type=Path, required=True)
    p.add_argument('--photos-dir', type=Path, required=True)
    p.add_argument('--out', type=Path, required=True)
    p.add_argument('--max-tilt', type=float, default=30)
    a = p.parse_args()
    if not 0 < a.max_tilt < 60:
        p.error('max-tilt must be between 0 and 60 degrees; rays must intersect Earth')
    meta = json.loads(a.positions.read_text())['photos']
    results = {}; features = []; validation = {}
    for name, row in meta.items():
        cam = camera(a.photos_dir / (name+'.JPG'))
        r, f, v = solve(name,row,cam,a.max_tilt)
        results[name] = r; features.extend(f); validation[name] = v
        print('\nFOTOGRAFIA:',name)
        print(json.dumps(r,indent=2))
        print('CONTRASTE NASA (no interviene en la busqueda):',json.dumps(v))
    a.out.mkdir(parents=True,exist_ok=False)
    (a.out/'geometria_orbital.json').write_text(json.dumps({'photos':results,'limitations':['WGS84 ellipsoid at zero height; no DEM or atmospheric refraction', 'Unknown camera attitude; tilt bound is a hypothesis, not a confidence interval', 'Sampled cone contours every 0.5 degrees; no additional orbit/time uncertainty buffer', 'Nadir rectangle illustrates one roll only', 'Bounding boxes not intended as high-resolution download requests']},indent=2))
    (a.out/'regiones_busqueda.geojson').write_text(json.dumps({'type':'FeatureCollection','features':features},indent=2))
    (a.out/'contraste_nasa.json').write_text(json.dumps(validation,indent=2))
    print('\nRESULTADOS:',a.out)

if __name__ == '__main__':
    main()
