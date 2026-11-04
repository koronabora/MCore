"""Conservative film-pack mapping from explicit part lists and unique release years."""
from collections import Counter
from pathlib import PurePosixPath
import re
from . import source_presentation

EXTRA=re.compile(r'(?i)(?:^|[/ ._\-])(sample|trailer|extras?|bonus|featurette|making[ ._-]+of|сэмпл|трейлер|доп(?:олнител[а-я]*)?|бонус[а-я]*)(?:$|[/ ._\-])')


def annotate(release, files):
    for file in files:
        if source_presentation.supplemental(release,file['name']):
            file['supplemental']=True
    if release.get('series'):
        return
    title=release.get('title','')
    listed=re.search(r'(?<!\d)(\d{1,2}(?:\s*,\s*\d{1,2})+)(?!\d)',title)
    years=sorted(set(re.findall(r'(?<!\d)(?:19|20)\d{2}(?!\d)',release.get('release_title',''))))
    if not listed:
        return
    parts=[int(n) for n in re.findall(r'\d+',listed[1])]
    if parts!=list(range(1,len(parts)+1)) or len(parts)!=len(years):
        return
    entries=[]
    for file in files:
        if file.get('supplemental'):
            continue
        leaf=PurePosixPath(file['name'].replace('\\','/')).stem
        dates=re.findall(r'(?<!\d)(?:19|20)\d{2}(?!\d)',leaf)
        if len(dates)!=1 or dates[0] not in years:
            return  # Incomplete/ambiguous pack: keep physical identities.
        year=dates[0]; number=years.index(year)+1
        ordinal=re.search(r'(?<!\d)(\d{1,2})[ ._-]+'+year,leaf)
        if ordinal and int(ordinal[1])!=number:
            return
        entries.append((file,leaf,year,number))
    if len(entries)!=len(years) or any(n!=1 for n in Counter(e[2] for e in entries).values()):
        return
    for file,leaf,year,number in entries:
        name=re.sub(r'^\('+year+r'\)\s*','',leaf)
        name=re.sub(r'\s*\[[^]]*\]\s*',' ',name).replace('_',' ').replace('.',' ').strip()
        file.update(episode='collection:year:'+year,season=None,number=number,
            work_name=name,work_year=int(year),work_kind='film',numbering_status='collection-year')
