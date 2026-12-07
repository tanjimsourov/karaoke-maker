import sys
from types import SimpleNamespace
import unittest
from unittest.mock import patch
from content_checker.visual import VisualAnalyzer


class CacheTests(unittest.TestCase):
    def run_pass(self,hits,enabled=True):
        class Frame:
            shape=(1,1,3);dtype='uint8';size=3
            def __init__(self,value):self.value=value
            def tobytes(self):return self.value
        class Capture:
            def __init__(self,*a):self.t=0
            def isOpened(self):return True
            def set(self,prop,value):self.t=value;return True
            def get(self,prop):return 25 if prop==1 else self.t
            def read(self):return True,Frame(b'aaa' if self.t<2000 else b'bbb')
            def release(self):pass
        class Detector:
            name='fake';categories=['nudity'];calls=0
            def predict(self,frame):self.calls+=1;return hits
        detector=Detector();analyzer=object.__new__(VisualAnalyzer)
        analyzer.cfg={'cache_identical_frames':enabled};analyzer.detectors=[detector]
        cv=SimpleNamespace(VideoCapture=Capture,CAP_PROP_FPS=1,CAP_PROP_POS_MSEC=2)
        with patch.dict(sys.modules,{'cv2':cv}):
            findings,report=analyzer._run_pass('clip',[0,1,2],1,3,3)
        return detector,findings,report

    def test_identical_pixels_reuse_prediction_without_losing_timecodes(self):
        d,h,r=self.run_pass([{'category':'nudity','label':'test'}])
        self.assertEqual(d.calls,2)
        self.assertEqual([x['timestamp_s'] for x in h],[0,1,2])
        self.assertEqual(r['prediction_cache_hits'],1)
        self.assertEqual(r['status'],'complete')

    def test_empty_predictions_are_cached_and_feature_can_be_disabled(self):
        d,h,r=self.run_pass([]);self.assertEqual(d.calls,2);self.assertEqual(h,[])
        d,h,r=self.run_pass([],False);self.assertEqual(d.calls,3);self.assertEqual(r['prediction_cache_hits'],0)

if __name__=='__main__':unittest.main()
