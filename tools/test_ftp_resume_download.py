import ftplib
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from ftp_cloud_batch import Remote


class ResumeDownloadTests(unittest.TestCase):
    def test_matching_partial_resumes_exact_offset(self):
        with tempfile.TemporaryDirectory() as folder:
            local=Path(folder)/'a.mp4';local.with_suffix('.part').write_bytes(b'ab')
            local.with_suffix('.download-state.json').write_text(json.dumps({'source':'/a.mp4','fingerprint':{'size':4,'modify':'1'}}))
            class FTP:
                def retrbinary(self,command,write,**kwargs):
                    self.offset=kwargs['rest'];write(b'cd')
            f=FTP();r=Remote({})
            with patch.object(r,'facts',return_value={'size':'4','modify':'1'}),patch.object(r,'retry',side_effect=lambda action:action(f)):
                r.download('/a.mp4',local,4)
            self.assertEqual(f.offset,2);self.assertEqual(local.read_bytes(),b'abcd')

    def test_changed_fingerprint_discards_old_prefix(self):
        with tempfile.TemporaryDirectory() as folder:
            local=Path(folder)/'a.mp4';local.with_suffix('.part').write_bytes(b'bad')
            local.with_suffix('.download-state.json').write_text(json.dumps({'source':'/a.mp4','fingerprint':{'size':4,'modify':'old'}}))
            class FTP:
                def retrbinary(self,command,write,**kwargs):
                    self.offset=kwargs['rest'];write(b'good')
            f=FTP();r=Remote({})
            with patch.object(r,'facts',return_value={'size':'4','modify':'new'}),patch.object(r,'retry',side_effect=lambda action:action(f)):
                r.download('/a.mp4',local,4)
            self.assertIsNone(f.offset);self.assertEqual(local.read_bytes(),b'good')

    def test_unsupported_rest_restarts_without_appending(self):
        with tempfile.TemporaryDirectory() as folder:
            local=Path(folder)/'a.mp4';local.with_suffix('.part').write_bytes(b'ab')
            local.with_suffix('.download-state.json').write_text(json.dumps({'source':'/a.mp4','fingerprint':{'size':4,'modify':'1'}}))
            class FTP:
                def retrbinary(self,command,write,**kwargs):
                    if kwargs.get('rest'):raise ftplib.error_perm('502 REST unsupported')
                    write(b'abcd')
            r=Remote({})
            with patch.object(r,'facts',return_value={'size':'4','modify':'1'}),patch.object(r,'retry',side_effect=lambda action:action(FTP())):
                r.download('/a.mp4',local,4)
            self.assertEqual(local.read_bytes(),b'abcd')

if __name__=='__main__':unittest.main()
