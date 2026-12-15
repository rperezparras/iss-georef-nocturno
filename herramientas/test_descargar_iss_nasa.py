import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock

from PIL import Image
import numpy as np
import rasterio
from rasterio.transform import from_origin

import descargar_iss_nasa as d


def row(pid=123):
    values={
        'images.mission':'ISS074','images.roll':'E','images.frame':str(pid),
        'images.directory':'ESC/large/ISS074','images.filename':f'ISS074-E-{pid}.JPG',
        'images.width':8256,'images.height':5504,'images.annotated':'N','images.cropped':'N',
        'images.filesize':1234567,'frames.pdate':'20260301','frames.ptime':'032111',
        'frames.elev':-35,'frames.cldp':10,'frames.fclt':400,'frames.camera':'Z9',
        'mlcoord.lat':40.5,'mlcoord.lon':-3.5,'mlcoord.resolution_long':8,'mlcoord.resolution_short':12,
        'mlcoord.ul_lat':40.7,'mlcoord.ul_lon':-3.7,'mlcoord.ur_lat':40.7,'mlcoord.ur_lon':-3.3,
        'mlcoord.lr_lat':40.3,'mlcoord.lr_lon':-3.3,'mlcoord.ll_lat':40.3,'mlcoord.ll_lon':-3.7,
    }
    return values


def rec(r,unknown=False,table='frames'):
    return d.record(r,table,d.BBOX_MADRID,50,0,25,-12,unknown,6)


class Response:
    def __init__(self,content,status=200,headers=None):
        self.content=content; self.status_code=status; self.headers=headers or {}; self.is_redirect=False
    def __enter__(self): return self
    def __exit__(self,*args): pass
    def raise_for_status(self):
        if self.status_code>=400: raise RuntimeError('HTTP '+str(self.status_code))
    def iter_content(self,chunk_size): yield self.content
    def close(self): pass


class CatalogTests(unittest.TestCase):
    def test_record(self):
        x=rec(row()); self.assertEqual(x['clase'],'alta'); self.assertEqual(x['res_max_m_px'],12)
        self.assertEqual(x['id'],'ISS074-E-123'); self.assertTrue(x['footprint'])
    def test_both_gsd(self):
        r=row(); r['mlcoord.resolution_short']=51; self.assertIsNone(rec(r))
        r['mlcoord.resolution_short']=None; self.assertIsNone(rec(r))
    def test_night_cloud_crop(self):
        for k,v in [('frames.elev',-2),('frames.cldp',50),('images.cropped','Y'),('images.annotated','Y')]:
            r=row();r[k]=v;self.assertIsNone(rec(r),k)
    def test_unknown_cloud(self):
        r=row();r['frames.cldp']=None;self.assertIsNone(rec(r));self.assertIsNotNone(rec(r,True))
    def test_intersection_center_outside(self):
        r=row();r['mlcoord.lon']=-2.85
        self.assertIsNotNone(rec(r))
        for k in list(r):
            if k.startswith('mlcoord.') and k.endswith('_lon'): r[k]+=2
        self.assertIsNone(rec(r))
    def test_invalid_footprint_center_fallback(self):
        r=row();r['mlcoord.ul_lat']=None
        x=rec(r);self.assertIsNone(x['footprint']);self.assertIn('centro',x['coincidencia_geografica'])
    def test_dedup(self):
        a=rec(row());b=dict(a,ancho=9000);self.assertEqual(d.dedup([a,b])[0]['ancho'],9000)
    def test_date_chunks(self):
        self.assertEqual(list(d.date_chunks('2020-06-01','2022-01-03',2)),[('20200601','20211231'),('20220101','20220103')])
    def test_api_error_not_empty(self):
        s=Mock();s.post.return_value.status_code=200;s.post.return_value.ok=True;s.post.return_value.is_redirect=False;s.post.return_value.json.return_value={'error':'bad key'}
        with self.assertRaises(RuntimeError): d.api_query(s,'FAKE',[],[])
    def test_api_query(self):
        s=Mock();s.post.return_value.status_code=200;s.post.return_value.ok=True;s.post.return_value.is_redirect=False;s.post.return_value.json.return_value=[row()]
        out=d.api_query(s,'FAKE',[('frames','elev','le',-12)],[('images','filename')]);self.assertEqual(len(out),1)
        data=s.post.call_args.kwargs['data']; self.assertEqual(data['query'],'frames|elev|le|-12');self.assertEqual(data['return'],'images|filename')
    def test_two_catalog_sources(self):
        a=row();b={k.replace('frames.','nadir.'):v for k,v in row(124).items()}
        s=Mock();s.post.return_value.status_code=200;s.post.return_value.ok=True;s.post.return_value.is_redirect=False;s.post.return_value.json.side_effect=[[a],[b]]
        args=d.make_parser().parse_args(['--buscar','--desde','2026-01-01','--hasta','2026-12-31','--pausa','0'])
        self.assertEqual(len(d.search(s,'FAKE',args)),2); self.assertEqual(s.post.call_count,2)
    def test_catalog_geojson_and_links(self):
        with tempfile.TemporaryDirectory() as t:
            p=Path(t); rows=[rec(row())]; d.save_catalog(p,rows,{'modo':'API'})
            self.assertEqual(len(json.loads((p/'huellas.geojson').read_text())['features']),1)
            (p/'links.csv').write_text('id,geotiff_url\nISS074-E-123,https://eol.jsc.nasa.gov/example.tif\n')
            d.merge_geotiff_links(rows,p/'links.csv');d.save_catalog(p,rows,{})
            self.assertEqual(d.load_catalog(p/'catalogo.json')[0][0]['geotiff_url'],'https://eol.jsc.nasa.gov/example.tif')
    def test_demo(self):
        self.assertEqual(len(d.from_ids([p[0] for p in d.SAMPLE],True)),3)
    def test_paths(self):
        with self.assertRaises(ValueError): d.image_url('../x','a.jpg')
        self.assertFalse(d.nasa_url('https://eol.jsc.nasa.gov.example.com/x'))


class DownloadTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.dest=Path(self.temp.name)/'test.JPG';buf=io.BytesIO();Image.new('RGB',(32,24),(20,40,60)).save(buf,format='JPEG');self.data=buf.getvalue();self.row={'ancho':32,'alto':24,'bytes':len(self.data)};self.url=d.original_url('ISS026-E-26484')
    def tearDown(self): self.temp.cleanup()
    def validate(self,p): return d.verify_jpeg(p,self.row)
    def test_full_and_skip(self):
        s=Mock();s.get.return_value=Response(self.data,headers={'Content-Length':str(len(self.data)),'ETag':'"1"'})
        self.assertIn('descargado',d.download(s,self.url,self.dest,self.validate,len(self.data)))
        self.assertIn('existente',d.download(s,self.url,self.dest,self.validate,len(self.data)));self.assertEqual(s.get.call_count,1)
    def test_resume(self):
        part=self.dest.with_name(self.dest.name+'.part');part.write_bytes(self.data[:200]); d.atomic_json(self.dest.with_name(self.dest.name+'.part.json'),{'url':self.url,'etag':'"1"'})
        s=Mock();s.get.return_value=Response(self.data[200:],206,{'Content-Range':f'bytes 200-{len(self.data)-1}/{len(self.data)}','ETag':'"1"'})
        d.download(s,self.url,self.dest,self.validate,len(self.data));self.assertEqual(self.dest.read_bytes(),self.data);self.assertEqual(s.get.call_args.kwargs['headers']['Range'],'bytes=200-')
    def test_html(self):
        s=Mock();s.get.return_value=Response(b'<html>error</html>',headers={'Content-Type':'text/html'})
        with self.assertRaises(RuntimeError): d.download(s,self.url,self.dest,self.validate)
        self.assertFalse(self.dest.exists())
    def test_invalid_existing_is_preserved(self):
        self.dest.write_bytes(b'keep');s=Mock()
        with self.assertRaises(RuntimeError):d.download(s,self.url,self.dest,self.validate)
        self.assertEqual(self.dest.read_bytes(),b'keep');s.get.assert_not_called()
    def test_truncated(self):
        s=Mock();s.get.return_value=Response(self.data[:300],headers={'Content-Length':str(len(self.data)),'ETag':'"1"'})
        with self.assertRaises(RuntimeError):d.download(s,self.url,self.dest,self.validate)
        self.assertFalse(self.dest.exists());self.assertTrue(self.dest.with_name(self.dest.name+'.part').exists())
    def test_geotiff(self):
        p=Path(self.temp.name)/'a.tif'
        with rasterio.open(p,'w',driver='GTiff',width=4,height=4,count=1,dtype='uint8',crs='EPSG:4326',transform=from_origin(-4,41,.001,.001)) as ds: ds.write(np.zeros((1,4,4),dtype='uint8'))
        self.assertTrue(d.verify_tiff(p));self.assertFalse(d.verify_tiff(self.dest))

if __name__=='__main__':unittest.main()
