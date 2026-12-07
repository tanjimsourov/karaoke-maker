import hashlib
import unittest
from unittest.mock import patch

from ftp_cloud_batch import Remote


class DigestTests(unittest.TestCase):
    def test_stream_hash_uses_large_blocks(self):
        class FTP:
            def retrbinary(self, command, callback, blocksize):
                self.blocksize = blocksize
                callback(b'first')
                callback(b'second')
        ftp = FTP()
        remote = Remote({})
        remote.retry = lambda operation: operation(ftp)
        self.assertEqual(remote.digest('/song.mp4'), hashlib.sha256(b'firstsecond').hexdigest())
        self.assertEqual(ftp.blocksize, 262144)

    def test_trickling_transfer_cannot_run_indefinitely(self):
        class FTP:
            def retrbinary(self, command, callback, blocksize):
                callback(b'late')
        remote = Remote({'verify_timeout_seconds': 10})
        remote.retry = lambda operation: operation(FTP())
        with patch('ftp_cloud_batch.time.monotonic', side_effect=[0, 11]):
            with self.assertRaises(TimeoutError):
                remote.digest('/song.mp4')


if __name__ == '__main__':
    unittest.main()
