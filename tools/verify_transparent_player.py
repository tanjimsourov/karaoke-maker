"""Playback-only browser checks. Does not convert audio/video or run models."""
import argparse
import json
from pathlib import Path
from playwright.sync_api import sync_playwright


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--base-url', required=True)
    parser.add_argument('--song', default='nicklas-new-eyes')
    parser.add_argument('--theme', type=Path, required=True)
    parser.add_argument('--report-dir', type=Path, required=True)
    args = parser.parse_args()
    args.report_dir.mkdir(parents=True, exist_ok=True)
    with sync_playwright() as pw:
        browser = pw.chromium.connect_over_cdp('http://127.0.0.1:9224')
        page = browser.contexts[0].new_page()
        try:
            page.goto(args.base_url.rstrip('/') + '/' + args.song + '/player.html')
            page.wait_for_function("() => document.querySelector('#audio').readyState>=1 && document.querySelector('#lyrics').readyState>=2", timeout=30000)
            info = page.evaluate("""() => {const a=document.querySelector('#audio'),v=document.querySelector('#lyrics');
                return {audio_duration:a.duration,video_duration:v.duration,width:v.videoWidth,height:v.videoHeight}}""")
            assert (info['width'], info['height']) == (1920, 1080)
            assert abs(info['audio_duration'] - info['video_duration']) < .15
            page.evaluate("document.querySelector('#audio').currentTime=60")
            page.wait_for_function("() => Math.abs(document.querySelector('#lyrics').currentTime-60)<.12 && document.querySelector('#lyrics').readyState>=2")
            alpha = page.evaluate("""() => {const v=document.querySelector('#lyrics'),c=document.createElement('canvas');
                c.width=v.videoWidth;c.height=v.videoHeight;const x=c.getContext('2d');x.drawImage(v,0,0);
                const d=x.getImageData(0,0,c.width,c.height).data;let lo=255,hi=0;
                for(let i=3;i<d.length;i+=4){lo=Math.min(lo,d[i]);hi=Math.max(hi,d[i])}return {min:lo,max:hi}}""")
            assert alpha['min'] == 0 and alpha['max'] == 255, alpha
            page.locator('#themeFile').set_input_files(str(args.theme.resolve()))
            page.wait_for_function("() => document.querySelector('#image').complete && document.querySelector('#image').naturalWidth>0")
            assert abs(page.locator('#audio').evaluate('(a)=>a.currentTime') - 60) < .12
            page.evaluate("async()=>{const a=document.querySelector('#audio');a.muted=true;await a.play()}")
            page.wait_for_function("() => document.querySelector('#audio').currentTime>61")
            playing = page.evaluate("() => ({audio:document.querySelector('#audio').currentTime,lyrics:document.querySelector('#lyrics').currentTime})")
            assert abs(playing['audio'] - playing['lyrics']) < .25, playing
            page.evaluate("document.querySelector('#audio').pause()")
            page.wait_for_function("() => document.querySelector('#lyrics').paused")
            page.screenshot(path=str(args.report_dir / (args.song + '-playback.png')), full_page=True)
            report = {'media': info, 'decoded_browser_alpha': alpha, 'playing_clock': playing,
                      'seek': 'passed', 'pause': 'passed', 'theme_change_keeps_audio_position': 'passed',
                      'scope': 'browser playback only; not listening or lyric-accuracy approval'}
            (args.report_dir / (args.song + '-player-verification.json')).write_text(json.dumps(report, indent=2))
            print(json.dumps(report, indent=2))
        finally:
            page.close()


if __name__ == '__main__':
    main()
