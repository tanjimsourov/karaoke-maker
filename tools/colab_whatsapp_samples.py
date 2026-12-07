"""Run in Colab: composite existing transparent lyrics into shareable MP4 previews."""
from pathlib import Path
import hashlib
import json
import subprocess
import time
import zipfile

ROOT = Path('/content/voxnova-whatsapp-samples')


def run(command):
    print(subprocess.list2cmdline(list(map(str, command))), flush=True)
    subprocess.run(list(map(str, command)), check=True)


def main():
    if not Path('/content').is_dir():
        raise RuntimeError('Cloud rendering only')
    ROOT.mkdir(exist_ok=True)
    source = Path('/content/transparent-whatsapp-input.zip')
    with zipfile.ZipFile(source) as archive:
        assert archive.testzip() is None
        for name in archive.namelist():
            assert (ROOT / name).resolve().is_relative_to(ROOT)
        archive.extractall(ROOT)
    output = ROOT / 'output'
    output.mkdir(exist_ok=True)
    start, length = 19.49, 13.89
    font = '/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf'
    if not Path(font).is_file():
        font = '/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf'
    alpha = subprocess.check_output(['ffmpeg','-v','error','-ss','26','-c:v','libvpx-vp9',
        '-i',str(ROOT/'lyrics-transparent.webm'),'-vf','alphaextract','-frames:v','1',
        '-f','rawvideo','-pix_fmt','gray','-'])
    assert min(alpha) == 0 and max(alpha) == 255, 'Source overlay is not transparent'
    records = []
    for index, theme in enumerate((1, 6), 1):
        name = f'Transparent Lyrics - Theme {index}.mp4'
        destination = output / name
        graph = ('[0:v]scale=1920:1080:force_original_aspect_ratio=decrease,'
                 'pad=1920:1080:(ow-iw)/2:(oh-ih)/2:color=black,setsar=1[bg];'
                 '[bg][1:v]overlay=shortest=1,'
                 f"drawtext=fontfile='{font}':text='TRANSPARENT LYRICS - THEME {index}':"
                 'fontsize=42:fontcolor=white:borderw=3:bordercolor=black:x=(w-tw)/2:y=50,'
                 f"drawtext=fontfile='{font}':text='Nicklas Sahl - New Eyes':"
                 'fontsize=30:fontcolor=white:borderw=2:bordercolor=black:x=(w-tw)/2:y=h-65[v]')
        run(['ffmpeg','-v','error','-y','-loop','1','-framerate','25','-i',ROOT/f'theme-{theme}.jpeg',
             '-ss',str(start),'-c:v','libvpx-vp9','-i',ROOT/'lyrics-transparent.webm',
             '-ss',str(start),'-i',ROOT/'karaoke.mp3','-filter_complex_threads','1',
             '-filter_complex',graph,'-map','[v]','-map','2:a:0','-t',str(length),
             '-r','25','-c:v','libx264','-preset','veryfast','-crf','20','-threads','2',
             '-pix_fmt','yuv420p','-c:a','aac','-b:a','192k','-movflags','+faststart',destination])
        run(['ffmpeg','-v','error','-xerror','-i',destination,'-f','null','-'])
        run(['ffmpeg','-v','error','-y','-ss','6','-i',destination,'-frames:v','1',output/f'theme-{index}-check.jpg'])
        records.append({'file':name,'bytes':destination.stat().st_size,
                        'sha256':hashlib.sha256(destination.read_bytes()).hexdigest()})
        (ROOT/'status.json').write_text(json.dumps({'completed':index,'total':2}))
    listing=ROOT/'concat.txt'
    listing.write_text(''.join("file '"+str(output/r['file'])+"'\n" for r in records))
    comparison=output/'Transparent Lyrics - Two Theme Comparison.mp4'
    run(['ffmpeg','-v','error','-y','-f','concat','-safe','0','-i',listing,
         '-c','copy','-movflags','+faststart',comparison])
    run(['ffmpeg','-v','error','-xerror','-i',comparison,'-f','null','-'])
    records.append({'file':comparison.name,'bytes':comparison.stat().st_size,
                    'sha256':hashlib.sha256(comparison.read_bytes()).hexdigest()})
    report={'compute':'Google Colab','source_song':'Nicklas Sahl - New Eyes',
            'source_output_interval_seconds':[start,start+length],
            'source_original_mp3_interval_seconds':[start-10,start+length-10],
            'transparency_alpha_range':[min(alpha),max(alpha)],
            'audio_lyrics_pair':'Existing MP3 and overlay retained; no retranscription or retiming',
            'comparison':'Same passage repeated on two themes',
            'scope':'Short visual samples; full song lyric accuracy and target Android hardware not certified',
            'files':records}
    for name in ('karaoke.mp3','lyrics.ass','lyrics-transparent.webm'):
        report[name+'_sha256']=hashlib.sha256((ROOT/name).read_bytes()).hexdigest()
    (output/'sample-test-report.json').write_text(json.dumps(report,indent=2))
    (output/'READ ME.txt').write_text('Share the MP4 files in WhatsApp. The comparison repeats the same short passage on two backgrounds.\nMP4 is a flattened sharing preview. The original transparent lyric asset is separate.\nThese short samples do not certify the full song lyrics or Android compatibility.\n')
    archive=ROOT/'Transparent Lyrics - WhatsApp Samples.zip'
    with zipfile.ZipFile(archive,'w',zipfile.ZIP_DEFLATED) as bundle:
        for file in output.iterdir():bundle.write(file,file.name)
    (ROOT/'status.json').write_text(json.dumps({'completed':3,'ready':True,
        'zip':str(archive),'bytes':archive.stat().st_size,'sha256':hashlib.sha256(archive.read_bytes()).hexdigest()}))
    print('SAMPLES_READY',flush=True)


if __name__ == '__main__':
    main()
