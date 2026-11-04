"""Public paginated video listings; authenticated torrent retrieval remains in Jackett."""
import re
from urllib.parse import urlparse, parse_qs
from bs4 import BeautifulSoup


def parse(provider, html, path):
    soup = BeautifulSoup(html, 'html.parser')
    for tag in soup.select('wbr'):
        tag.unwrap()
    soup.smooth()
    rows, links = [], set()
    query = parse_qs(urlparse(path).query)
    if provider == 'kinozal':
        if not soup.select('td.nam'):
            raise ValueError('Kinozal archive listing unavailable')
        for tr in soup.select('tr:has(td.nam)'):
            a = tr.select_one('td.nam a[href^="/details.php?id="]')
            cells = tr.select('td')
            if a and len(cells) >= 6:
                rows.append({'Id': parse_qs(urlparse(a['href']).query)['id'][0], 'Title': re.sub(r'\s+', ' ', a.get_text()).strip(),
                             'Size': cells[3].get_text(' ', strip=True), 'Seeds': cells[4].get_text(), 'Peers': cells[5].get_text()})
        category = query.get('c', ['1002'])[0]
        page = int(query.get('page', ['0'])[0])
        pages = []
        for a in soup.select('a[href*="page="]'):
            values = parse_qs(urlparse(a['href']).query)
            if values.get('c', [category])[0] == category and values.get('page', [''])[0].isdigit():
                following = int(values['page'][0])
                if following > page:
                    pages.append(following)
        if pages:
            links.update(f'/browse.php?c={category}&page={p}' for p in pages)
    else:
        root = soup.select_one('#c-2')
        is_index = path.startswith('/forum/index.php')
        if is_index:
            containers = soup.select('#c-2, #c-18, #c-20, #c-28, #c-10, #c-39')
            if not containers:
                raise ValueError('RuTracker categories unavailable')
            forums = [a for c in containers for a in c.select('.forumlink a[href], .subforums a[href]')]
        else:
            if not soup.select('.forumlink, .torTopic, #forum-title, .nav'):
                raise ValueError('RuTracker archive unavailable')
            forums = soup.select('.forumlink a[href]')
        for a in forums:
            if re.search(r'(?i)помощ|обсуж|^звуковые дорожки|^авторский перевод|^закадровый перевод|заявк|предложен|подборки ссылок|акт[её]р|режисс[её]р|саундтрек|озвуч', a.get_text()):
                continue
            match = re.search(r'viewforum\.php\?f=(\d+)', a['href'])
            if match:
                links.add('/forum/viewforum.php?f='+match[1])
        for a in soup.select('a.torTopic[href]'):
            match = re.search(r'\bt=(\d+)', a['href'])
            tr = a.find_parent('tr')
            if not match or tr is None:
                continue
            def text(selector):
                node = tr.select_one(selector)
                return node.get_text('', strip=True) if node else ''
            rows.append({'Id': match[1], 'Title': re.sub(r'\s+', ' ', a.get_text()).strip(), 'Size': text('a.f-dl'),
                         'Seeds': text('.seedmed'), 'Peers': text('.leechmed')})
        if not is_index:
            forum = query['f'][0]; start = int(query.get('start', ['0'])[0]); pages = []
            for a in soup.select('a[href*="viewforum.php"][href*="start="]'):
                values = parse_qs(urlparse(a['href']).query)
                if values.get('f', [''])[0] == forum and values.get('start', [''])[0].isdigit() and int(values['start'][0]) > start:
                    pages.append(int(values['start'][0]))
            if pages:
                links.update(f'/forum/viewforum.php?f={forum}&start={p}' for p in pages)
    for row in rows:
        row['TitleOrigin'] = 'tracker-list'
        # Listing HTML may expose magnets directly. Keep them without an extra
        # topic request; never derive an infohash from the numeric topic ID.
        rid=str(row['Id'])
        topic=next((a for a in soup.select('a.torTopic[href]') if parse_qs(urlparse(a['href']).query).get('t')==[rid]),None) if provider=='rutracker' else soup.select_one(f'td.nam a[href="/details.php?id={rid}"]')
        tr=topic.find_parent('tr') if topic else None
        if tr:
            magnet=tr.select_one('a[href^="magnet:?"]')
            if magnet and re.search(r'xt=urn:btih:(?:[a-fA-F0-9]{40}|[A-Z2-7]{32})(?:&|$)',magnet['href']):
                row['Magnet']=magnet['href']
    return rows, sorted(links)


def section(provider, path):
    values = parse_qs(urlparse(path).query)
    return ('category:'+values.get('c',['root'])[0]) if provider == 'kinozal' else ('forum:'+values.get('f',['root'])[0])


def sections(provider, html, path):
    """Discover actual tracker section names, including serial subforums."""
    soup = BeautifulSoup(html, 'html.parser')
    found = []
    if provider == 'kinozal':
        for option in soup.select('select[name="c"] option'):
            value=option.get('value',''); title=option.get_text(' ',strip=True)
            if value in ('1001','45','46','1003','20','21','22'):
                found.append(dict(path=f'/browse.php?c={value}&page=0',title=title,series=True))
    else:
        for link in soup.select('.forumlink a[href], .subforums a[href]'):
            match=re.search(r'viewforum\.php\?f=(\d+)',link['href'])
            if not match:
                continue
            category=link.find_parent(id=re.compile(r'^c-\d+$'))
            title=link.get_text('',strip=True)
            if re.search(r'(?i)помощ|обсуж|^переводы:|^звуковые дорожки|^авторский перевод|^закадровый перевод|заявк|предложен|подборки ссылок|акт[её]р|режисс[её]р|саундтрек|озвуч',title):
                continue
            serial=bool(category and category.get('id')=='c-18' or re.search(r'(?i)сериал|аниме|мультфильм|мультсериал',title))
            found.append(dict(path='/forum/viewforum.php?f='+match[1],title=title,series=serial))
    return found


async def page(metadata, provider, path, include_sections=False):
    valid = r'/browse\.php\?c=(?:1|20|21|22|45|46|1001|1002|1003|1006)&page=\d+' if provider == 'kinozal' else r'/forum/(?:index\.php|viewforum\.php\?f=\d+(?:&start=\d+)?)'
    if not re.fullmatch(valid, path):
        raise ValueError('Invalid archive cursor')
    html = await metadata.html(provider, path)
    result = parse(provider, html, path)
    return (*result, sections(provider,html,path)) if include_sections else result
