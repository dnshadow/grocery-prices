"""從英文維基百科條目取代表照片（Wikimedia Commons 自由授權），連同作者與授權存成 data/photos.json。

想換掉某張照片：在 scripts/photo_overrides.json 寫 {"品項id": "File:檔名.jpg"}，下次執行就會用指定的檔案。
"""
import html, json, os, re, urllib.parse, urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
UA = {'User-Agent': 'grocery-prices/1.1 (personal non-commercial grocery app; GitHub Actions)'}


def api(host, params):
    q = urllib.parse.urlencode({**params, 'format': 'json', 'formatversion': 2})
    req = urllib.request.Request(f'https://{host}/w/api.php?{q}', headers=UA)
    with urllib.request.urlopen(req, timeout=60) as r:
        return json.load(r)


def clean(s):
    s = re.sub(r'<[^>]+>', '', s or '')
    return html.unescape(s).strip()[:120]


def chunks(xs, n=40):
    for i in range(0, len(xs), n):
        yield xs[i:i + n]


def main():
    with open(os.path.join(ROOT, 'scripts', 'items_map.json'), encoding='utf-8') as f:
        items = json.load(f)
    op = os.path.join(ROOT, 'scripts', 'photo_overrides.json')
    overrides = json.load(open(op, encoding='utf-8')) if os.path.exists(op) else {}
    titles = sorted({it['wiki'] for it in items if it.get('wiki') and it['id'] not in overrides})
    page_img = {}
    for batch in chunks(titles):
        res = api('en.wikipedia.org', {'action': 'query', 'prop': 'pageimages', 'piprop': 'name', 'pilicense': 'free', 'redirects': 1, 'titles': '|'.join(batch)})
        q = res.get('query', {})
        back = {}
        for n in q.get('normalized', []) + q.get('redirects', []):
            back[n['to']] = back.get(n['from'], n['from'])
        for p in q.get('pages', []):
            if p.get('pageimage'):
                page_img[back.get(p['title'], p['title'])] = 'File:' + p['pageimage']
    files = {}
    for it in items:
        f = overrides.get(it['id']) or page_img.get(it.get('wiki'))
        if f:
            files[it['id']] = f
    info = {}
    for batch in chunks(sorted(set(files.values()))):
        res = api('commons.wikimedia.org', {'action': 'query', 'prop': 'imageinfo', 'iiprop': 'url|extmetadata', 'iiurlwidth': 720, 'titles': '|'.join(batch)})
        q = res.get('query', {})
        back = {n['to']: n['from'] for n in q.get('normalized', [])}
        for p in q.get('pages', []):
            ii = (p.get('imageinfo') or [None])[0]
            if not ii:
                continue
            meta = ii.get('extmetadata', {})
            g = lambda k: (meta.get(k) or {}).get('value', '')
            info[back.get(p['title'], p['title'])] = {
                'src': ii.get('thumburl') or ii.get('url'), 'page': ii.get('descriptionurl'),
                'author': clean(g('Artist')) or '不詳', 'license': clean(g('LicenseShortName')) or '見原始頁面', 'licenseUrl': g('LicenseUrl')}
    out = {iid: info[f] for iid, f in files.items() if f in info}
    with open(os.path.join(ROOT, 'data', 'photos.json'), 'w', encoding='utf-8') as fh:
        json.dump(out, fh, ensure_ascii=False, indent=0)
    print(f'照片：{len(out)} 張')


if __name__ == '__main__':
    main()
