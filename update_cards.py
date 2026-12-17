#!/usr/bin/env python3
"""Append published Encore cards; never alter existing card records or IDs."""
import argparse
import collections
import json
import re
import time
from pathlib import Path
from urllib.parse import urlencode, urljoin, urlsplit, parse_qs
from urllib.request import Request, urlopen
from bs4 import BeautifulSoup

BASE = 'https://dcd.aikatsu.com/encore/cardlist/'
HOST = 'dcd.aikatsu.com'
PROMO = '629901'
PATTERN = re.compile(r'(?P<base>E(?:\d+|P)-\d+)_(?P<rarity>ER|PR|R|N)(?P<variant>_p\d+)?', re.I)
FILE_PATTERN = re.compile(PATTERN.pattern + r'\.(?:webp|png|jpe?g)$', re.I)
TOTAL = re.compile(r'見つかったカード\s*([\d,]+)\s*枚')


def get(url):
    time.sleep(1)
    request = Request(url, headers={'User-Agent': 'AikatsuCardAlbum/1.0 (public card-list check)'})
    with urlopen(request, timeout=35) as response:
        if urlsplit(response.geturl()).hostname != HOST:
            raise RuntimeError('Unexpected redirect')
        return BeautifulSoup(response.read(), 'html.parser'), response.geturl()


def series_of(number):
    match = PATTERN.fullmatch(number)
    if not match:
        return None
    return 'promo' if match['base'].upper().startswith('EP-') else int(match['base'][1:].split('-')[0])


def discover(soup):
    # The official filter shows the available rounds. Read labels, not a fixed list.
    text = soup.get_text(' ', strip=True).translate(str.maketrans('０１２３４５６７８９', '0123456789'))
    rounds = {int(n): str(629000+int(n)) for n in re.findall(r'(?<!\d)(\d{1,2})\s*弾', text) if int(n)>0}
    # Prefer explicit official values when present, otherwise follow the observed series code pattern.
    for tag in soup.find_all(['button','option','a','label']):
        label = tag.get_text(' ', strip=True).translate(str.maketrans('０１２３４５６７８９', '0123456789'))
        match = re.fullmatch(r'(\d{1,2})\s*弾', label)
        if not match:
            continue
        for attr in ('value','data-value','data-series','data-id','href'):
            value = str(tag.get(attr,''))
            code = re.search(r'(?<!\d)(629\d{3})(?!\d)',value)
            if code:
                rounds[int(match[1])] = code[1]
                break
    if not rounds:
        raise RuntimeError('No round labels detected; official page may have changed')
    return rounds


def parse(soup, url):
    found = {}
    for tag in soup.find_all(['img','source','a']):
        for attr in ('src','data-src','data-original','data-lazy-src','data-lazy','srcset','data-srcset','href'):
            value = tag.get(attr,'')
            if not isinstance(value,str):
                continue
            for raw in re.split(r'[\s,]+',value):
                if not raw:
                    continue
                absolute = urljoin(url,raw)
                parts = urlsplit(absolute)
                if parts.scheme != 'https' or parts.hostname != HOST or '/images/cardlist/card/' not in parts.path:
                    continue
                filename = parts.path.rsplit('/',1)[-1]
                match = FILE_PATTERN.fullmatch(filename)
                if not match:
                    continue  # back images, thumbnails without a full ID, etc.
                base = match['base'].upper(); rarity = match['rarity'].upper(); variant = (match['variant'] or '').lower()
                number = base+'_'+rarity+variant
                group = 'promo' if base.startswith('EP-') else ('parallel' if variant else 'normal')
                card_id = base if group=='normal' else number
                card = {'id':card_id,'number':number,'rarity':rarity,'group':group,'image':absolute}
                # Only use an explicit card-name attribute; alt text often contains just the number.
                name = tag.get('data-card-name') or tag.get('data-cardname')
                if isinstance(name,str) and name.strip() and len(name)<100:
                    card['name']=name.strip()
                if number not in found or ('name' in card and 'name' not in found[number]):
                    found[number]=card
    return found


def list_url(code, page=None):
    params={'search':'true','series':code}
    if page is not None:
        params['page']=page
    return BASE+'?'+urlencode(params)


def fetch_series(code, expected):
    soup,url=get(list_url(code))
    count=TOTAL.search(soup.get_text(' ',strip=True))
    if not count:
        raise RuntimeError(f'{expected}: official result count missing')
    total=int(count[1].replace(',',''))
    found=parse(soup,url)
    # Current pages include all card images in the HTML. If that changes, try pagination.
    for page in range(2,101):
        if len(found)>=total:
            break
        old=len(found)
        next_soup,next_url=get(list_url(code,page))
        found.update(parse(next_soup,next_url))
        if len(found)==old:
            break
    if total<=0 or len(found)!=total:
        raise RuntimeError(f'{expected}: expected {total} cards, extracted {len(found)}; not saving anything')
    if any(series_of(n)!=expected for n in found):
        raise RuntimeError(f'{expected}: unexpected round/promo in response')
    print(f'{expected}: official count {total}, extracted {len(found)}; {dict(collections.Counter(c["group"] for c in found.values()))}')
    return found


def merge(old, fresh):
    if not isinstance(old,list) or not old:
        raise ValueError('cards.json must be a nonempty array')
    ids=set(); numbers=set(); normal_bases={}
    for c in old:
        i=c['id']; n=c.get('number',i)
        if i in ids or n in numbers:
            raise ValueError(f'Duplicate existing ID/number: {i} {n}')
        ids.add(i); numbers.add(n)
        m=PATTERN.fullmatch(n)
        if m and c.get('group')=='normal':
            normal_bases[m['base']]=n
    added=[]
    for n,c in sorted(fresh.items(),key=lambda pair:(str(series_of(pair[0])).zfill(4), int(PATTERN.fullmatch(pair[0])['base'].split('-')[-1]), pair[0])):
        if n in numbers:
            continue
        if c['id'] in ids:
            raise ValueError(f'ID collision: {c["id"]}; not changing existing card')
        if c['group']=='normal' and c['id'] in normal_bases:
            raise ValueError(f'Existing normal card has a different number: {c["id"]}')
        added.append(c); ids.add(c['id']); numbers.add(n)
    return old+added,added


def main():
    ap=argparse.ArgumentParser()
    ap.add_argument('--dry-run',action='store_true')
    ap.add_argument('--file',type=Path,default=Path('cards.json'))
    args=ap.parse_args()
    old=json.loads(args.file.read_text(encoding='utf-8'))
    soup,_=get(BASE)
    rounds=discover(soup)
    # Existing rounds must not silently disappear from discovery. Include 1/2 as known baseline.
    for round_no in {1,2}|{series_of(c.get('number',c['id'])) for c in old if isinstance(series_of(c.get('number',c['id'])),int)}:
        rounds.setdefault(round_no,str(629000+round_no))
    print('Detected round codes:',rounds)
    fresh={}
    for round_no,code in sorted(rounds.items()):
        fresh.update(fetch_series(code,round_no))
    fresh.update(fetch_series(PROMO,'promo'))
    # First-run sanity guard based on the current published 1/2 round lists.
    for r,minimum in ((1,85),(2,85)):
        actual=sum(series_of(n)==r and c['group']=='normal' for n,c in fresh.items())
        if actual<minimum:
            raise RuntimeError(f'Round {r}: only {actual} normal cards; aborting update')
    merged,added=merge(old,fresh)
    print('Existing:',len(old),'New:',len(added),'Total:',len(merged))
    print('New cards:',', '.join(c['number'] for c in added) or '(none)')
    if args.dry_run:
        print('DRY RUN: no changes written')
    elif added:
        tmp=args.file.with_suffix('.json.tmp')
        tmp.write_text(json.dumps(merged,ensure_ascii=False,indent=2)+'\n',encoding='utf-8')
        tmp.replace(args.file)
        print('Saved cards.json')

if __name__=='__main__':
    main()
