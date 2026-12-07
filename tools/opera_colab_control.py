"""Use the user's existing Opera CDP session; never launch a browser/profile."""
import argparse
import base64
import json
import sys
import zlib
from pathlib import Path
from playwright.sync_api import sync_playwright, expect


def main():
    sys.stdout.reconfigure(encoding='utf-8')
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--endpoint', default='http://127.0.0.1:9224')
    p.add_argument('--url-fragment', default='empty.ipynb')
    p.add_argument('--cell', type=Path)
    p.add_argument('--inspect', action='store_true')
    p.add_argument('--download-dir', type=Path)
    args = p.parse_args()
    with sync_playwright() as pw:
        browser = pw.chromium.connect_over_cdp(args.endpoint)
        pages = [x for c in browser.contexts for x in c.pages if args.url_fragment in x.url]
        if len(pages) != 1:
            raise ValueError('Expected one matching Colab tab')
        page = pages[0]
        if args.cell:
            editors = page.locator('textarea.inputarea')
            editor = editors.last
            editor.focus()
            editor.press('Control+A')
            editor.press('Backspace')
            source = args.cell.read_text(encoding='utf-8')
            code = 'exec(' + repr(source) + ')'
            if len(source) > 6000:
                payload = base64.b64encode(zlib.compress(source.encode())).decode()
                code = "exec(__import__('zlib').decompress(__import__('base64').b64decode(" + repr(payload) + ')))'
            page.keyboard.insert_text(code)
            if args.download_dir:
                args.download_dir.mkdir(parents=True, exist_ok=True)
                with page.expect_download(timeout=180000) as pending:
                    page.get_by_role('button', name='Run cell', exact=True).last.click()
                download = pending.value
                target = args.download_dir / Path(download.suggested_filename).name
                if target.exists():
                    raise FileExistsError('Download already exists: ' + str(target))
                download.save_as(target)
                print('DOWNLOADED', target)
            else:
                page.get_by_role('button', name='Run cell', exact=True).last.click()
            if args.cell.name == 'colab_karaoke_status.py':
                expect(page.get_by_role('region', name='Cell 0 output', exact=True)).to_contain_text('KARAOKE_STATUS {', timeout=20000)
        output = page.get_by_role('region', name='Cell 0 output', exact=True)
        print(output.inner_text()[-18000:] if output.count() and not args.inspect else page.locator('body').inner_text()[-18000:])
        if args.inspect:
            print(json.dumps(page.locator('textarea').evaluate_all(
                "els=>els.map(x=>({label:x.getAttribute('aria-label'),cls:x.className}))")))
            print(json.dumps(page.locator('[aria-label]').evaluate_all(
                "els=>els.map(x=>x.getAttribute('aria-label')).filter(x=>/connect|runtime|run cell|code cell/i.test(x))")))


if __name__ == '__main__':
    main()
