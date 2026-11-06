from mcore.catalog import normalize
from mcore.identity import compatible, facts, identity_name


def test_technical_aliases_do_not_merge_unrelated_series():
    a=normalize('kinozal',{'Id':'1','Title':'Ветролом (1 сезон: 1-13 серии из 13) / 2024 / ПМ / WEB-DLRip'})
    b=normalize('kinozal',{'Id':'2','Title':'Клинок зла (1 сезон: 1-12 серии из 12) / 2024 / ПМ / WEB-DLRip'})
    assert a['movie']!=b['movie']
    assert not facts(a)['foreign'] and not facts(b)['foreign']
    assert not compatible(a,b)


def test_episode_counts_are_not_original_titles():
    a=normalize('rutracker',{'Id':'1','Title':'Кукольник / E1-4 of 4 [2022, WEB-DL]'})
    b=normalize('rutracker',{'Id':'2','Title':'Семейные тайны / E1-4 of 4 [2022, WEB-DL]'})
    assert not facts(a)['foreign'] and not facts(b)['foreign']
    assert not compatible(a,b)


def test_real_original_titles_survive_technical_filter():
    for title in ('Web of Lies','Original Sin','Dublin Murders','E.T. the Extra-Terrestrial','Submarine'):
        assert identity_name(title)
    a=normalize('kinozal',{'Id':'1','Title':'Разочарование (1-2, 5 сезоны: 1-30 серии) / Disenchantment / 2018-2023 / ПМ / WEB-DLRip'})
    assert facts(a)['foreign']=={'disenchantment'}
