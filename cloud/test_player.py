"""Real browser playback clock/theme/seek checks with synthetic audio, no cloud account."""
import io
import json
import re
from pathlib import Path
import unittest
import wave
from playwright.sync_api import sync_playwright


class PlayerTests(unittest.TestCase):
    def test_audio_clock_seek_pause_speed_theme_and_next_song(self):
        buffer=io.BytesIO()
        with wave.open(buffer,'wb') as wav:
            wav.setnchannels(1);wav.setsampwidth(2);wav.setframerate(8000)
            wav.writeframes(b'\0\0'*8000*16)
        audio=buffer.getvalue()
        html=Path(__file__).with_name('player.html').read_text()
        manifest={'assets':{'instrumental':{'url':'http://test.local/audio.wav'}},'url_expires_in':900,
                  'lyrics':[{'line_index':0,'part':'singer_lead','start_ms':11000,'end_ms':13000,
                             'words':[{'text':'Hej','start_ms':11000,'end_ms':13000}]}],
                  'color_palette':{'singer_lead':'#FFA500'}}
        errors=[]
        with sync_playwright() as p:
            browser=p.chromium.launch(headless=True)
            page=browser.new_page()
            page.on('pageerror',lambda error:errors.append(str(error)))
            def route(request):
                path=request.request.url.split('test.local')[-1]
                if path=='/player':request.fulfill(body=html,content_type='text/html')
                elif path=='/audio.wav':
                    requested=request.request.headers.get('range')
                    if requested:
                        match=re.match(r'bytes=(\d+)-(\d*)',requested)
                        start=int(match[1]);end=int(match[2]) if match[2] else len(audio)-1
                        request.fulfill(status=206,body=audio[start:end+1],content_type='audio/wav',
                            headers={'Accept-Ranges':'bytes','Content-Range':f'bytes {start}-{end}/{len(audio)}'})
                    else:request.fulfill(body=audio,content_type='audio/wav',headers={'Accept-Ranges':'bytes'})
                elif path=='/v1/auth/token':request.fulfill(json={'access_token':'test'})
                elif path.startswith('/v1/catalog/tracks'):request.fulfill(json=[{'track_id':'one','artist':'Artist','title':'Song'}])
                elif path.endswith('/manifest'):request.fulfill(json=manifest)
                elif path=='/v1/telemetry/heartbeat':request.fulfill(status=202,json={'status':'accepted'})
                else:request.fulfill(status=404)
            page.route('http://test.local/**',route)
            page.goto('http://test.local/player')
            page.locator('#login').evaluate('(e)=>e.open=true')
            for id,value in [('tenant','pilot'),('endpoint','device'),('secret','password')]:page.fill('#'+id,value)
            page.click('#connect')
            page.wait_for_function("document.querySelector('#tracks').options.length===2")
            page.select_option('#tracks','one')
            page.wait_for_function("document.querySelector('#audio').readyState>=4")
            page.wait_for_function("document.querySelector('#badge').classList.contains('intro')")
            page.evaluate("document.querySelector('#audio').currentTime=12")
            try:
                page.wait_for_function("document.querySelector('.active')?.style.width==='50%'",timeout=5000)
            except Exception:
                print('PLAYER DEBUG',page.evaluate("({time:document.querySelector('#audio').currentTime,ready:document.querySelector('#audio').readyState,markup:document.querySelector('#lines').innerHTML,error:document.querySelector('#error').textContent})"),errors)
                raise
            self.assertEqual(page.locator('#badge.intro').count(),0)
            page.select_option('#speed','1.25')
            self.assertEqual(page.locator('#audio').evaluate('(a)=>a.playbackRate'),1.25)
            before=page.locator('#audio').evaluate('(a)=>a.currentTime')
            page.select_option('#theme','#eeeeee')
            self.assertAlmostEqual(page.locator('#audio').evaluate('(a)=>a.currentTime'),before,places=1)
            page.evaluate("document.querySelector('#audio').muted=true; document.querySelector('#audio').play()")
            page.wait_for_function("document.querySelector('#audio').currentTime>12.1")
            page.evaluate("document.querySelector('#audio').pause()")
            at=page.locator('#audio').evaluate('(a)=>a.currentTime')
            page.wait_for_timeout(150)
            self.assertAlmostEqual(page.locator('#audio').evaluate('(a)=>a.currentTime'),at,places=2)
            page.evaluate("load('two')")
            page.wait_for_function("trackId==='two' && document.querySelector('#audio').readyState>=1")
            self.assertAlmostEqual(page.locator('#audio').evaluate('(a)=>a.currentTime'),0,places=1)
            browser.close()
        self.assertEqual(errors,[])


if __name__=='__main__':unittest.main()
