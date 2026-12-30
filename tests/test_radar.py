"""Testes do radar: nao usam internet nem gastam cota."""
import csv
import datetime as dt
import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import radar_extra as r  # noqa: E402

HOJE = dt.date(2026, 12, 29)
AGORA = dt.datetime(2026, 12, 29, 9, tzinfo=dt.timezone.utc)
GUA = {'id': 'gua', 'nome': 'Guatemala', 'origens': ['IGU'], 'destinos': ['GUA'], 'inicio': '2026-12-07', 'fim': '2027-04-16', 'min': 10, 'max': 11, 'passo': 7}


@pytest.fixture
def pasta(tmp_path, monkeypatch):
    monkeypatch.setattr(r, 'AQUI', str(tmp_path))
    (tmp_path / 'rotas.json').write_text('{"rotas": []}', encoding='utf-8')
    return tmp_path


def linha(dia, ida, preco, rota='gua', fonte='extra', volta='2027-03-20'):
    return {'consultado': f'{dia}T12:00:00+00:00', 'rota': rota, 'origem': 'IGU', 'destino': 'GUA', 'ida': ida, 'volta': volta,
            'tarifa': preco, 'fonte': fonte, 'conexao_max_min': 60, 'filtro_conexao': 240, 'cia': 'X', 'paradas': '1'}


def gravar(pasta, linhas):
    with open(pasta / 'historico.csv', 'w', newline='', encoding='utf-8') as f:
        w = csv.DictWriter(f, fieldnames=r.CAMPOS)
        w.writeheader()
        w.writerows({c: l.get(c) for c in r.CAMPOS} for l in linhas)


def test_antecedencia_minima_pula_as_proximas_semanas_e_mantem_a_grade():
    idas = sorted({i for i, _ in r.candidatos({**GUA, 'antecedencia_min': 30}, HOJE)})
    assert idas[0] >= '2027-01-28'
    assert all((dt.date.fromisoformat(i) - dt.date(2026, 12, 7)).days % 7 == 0 for i in idas)


def test_sem_antecedencia_vale_o_padrao_de_dois_dias():
    assert min(i for i, _ in r.candidatos(GUA, HOJE)) == '2027-01-04'


def test_trecho_so_de_ida_nao_tem_volta():
    rota = {**GUA, 'inicio': '2027-01-21', 'fim': '2027-01-21', 'passo': 1, 'trecho': 'ida'}
    assert list(r.candidatos(rota, HOJE)) == [('2027-01-21', '')]


def test_volta_em_fixa_o_dia_da_volta():
    rota = {'id': 'x', 'inicio': '2027-04-10', 'fim': '2027-04-11', 'min': 8, 'max': 9, 'passo': 1, 'volta_em': '2027-04-19'}
    assert list(r.candidatos(rota, HOJE)) == [('2027-04-10', '2027-04-19'), ('2027-04-11', '2027-04-19')]


def test_volta_min_descarta_volta_antes_do_dia():
    rota = {'id': 'x', 'inicio': '2027-04-10', 'fim': '2027-04-11', 'min': 1, 'max': 2, 'passo': 1, 'volta_min': '2027-04-12'}
    assert list(r.candidatos(rota, HOJE)) == [('2027-04-10', '2027-04-12'), ('2027-04-11', '2027-04-12'), ('2027-04-11', '2027-04-13')]


def test_escolher_respeita_quantidade_peso_e_nao_repete_no_dia():
    rotas = [{**GUA, 'peso': 1}, {**GUA, 'id': 'jpa', 'peso': 5}]
    estado = {'ultimo': {}, 'consultas': {}}
    ids = [e[1]['id'] for e in r.escolher(rotas, estado, 6, HOJE, AGORA)]
    assert len(ids) == 6 and ids.count('jpa') > ids.count('gua') >= 1
    chaves = [f"gua|{i}|{v}" for i, v in r.candidatos(GUA, HOJE)]
    visto = {'ultimo': {c: AGORA.isoformat() for c in chaves}, 'consultas': {}}
    assert r.escolher([GUA], visto, 3, HOJE, AGORA) == []


def test_referencia_precisa_de_cinco_dias():
    pontos = [{'dia': f'2026-12-{d:02}', 'preco': p} for d, p in ((1, 100), (3, 110), (5, 120), (7, 130))]
    assert r.referencia(pontos, '2026-12-29') == {'dias': 4}
    ref = r.referencia(pontos + [{'dia': '2026-12-09', 'preco': 140}], '2026-12-29')
    assert ref['normal'] == 120 and ref['minimo'] == 100 and ref['bom'] == 110


def test_normal_separa_os_meses_e_ignora_o_robo_antigo():
    linhas = [linha('2026-12-01', '2027-01-10', 9000), linha('2026-12-01', '2027-03-10', 5000), linha('2026-12-02', '2027-03-10', 1000, fonte='universidade')]
    meses = r.serie_por_mes(linhas)['gua']
    assert [p['preco'] for p in meses['2027-01']] == [9000]
    assert [p['preco'] for p in meses['2027-03']] == [5000]


def alertas_de(pontos):
    base = {'origem': 'IGU', 'destino': 'GUA', 'volta': '', 'fonte': 'extra'}
    return r.gerar_alertas({'gua': [{**base, **p} for p in pontos]}, {}, {'gua': 'Guatemala'}, AGORA)


def test_queda_so_entre_precos_comparaveis_e_sem_dizer_agora(pasta):
    a = alertas_de([{'dia': '2026-12-01', 'preco': 5000, 'ida': '2027-03-01'}, {'dia': '2026-12-03', 'preco': 4000, 'ida': '2027-03-08'}])
    assert [x['tipo'] for x in a] == ['queda']
    assert 'chegou a R$ 4.000' in a[0]['mensagem'] and 'agora' not in a[0]['mensagem'] and ', só ida)' in a[0]['mensagem']
    assert alertas_de([{'dia': '2026-12-01', 'preco': 5000, 'ida': '2027-01-20'}, {'dia': '2026-12-03', 'preco': 4000, 'ida': '2027-03-08'}]) == []


def test_publicar_descarta_preco_que_a_consulta_mais_nova_nao_achou(pasta):
    gravar(pasta, [linha('2026-11-28', '2027-03-10', 5000), linha('2026-12-28', '2027-03-10', None), linha('2026-12-28', '2027-03-15', 6000)])
    r.publicar([GUA], {'ultimo': {}}, AGORA, 0, 90, {'rotas': []}, {'por_rodada': 7})
    d = json.loads((pasta / 'precos-extra.json').read_text(encoding='utf-8'))
    assert [o['ida'] for o in d['ofertas']] == ['2027-03-15']
    assert [s['ida'] for s in d['sem_voo']] == ['2027-03-10']
    assert d['config'] == {'por_rodada': 7} and '2027-03' in d['referencias_mes']['gua']


def test_preco_volta_a_valer_se_o_voo_reaparece(pasta):
    gravar(pasta, [linha('2026-12-20', '2027-03-10', None), linha('2026-12-28', '2027-03-10', 5000)])
    r.publicar([GUA], {'ultimo': {}}, AGORA, 0, 90, {'rotas': []})
    d = json.loads((pasta / 'precos-extra.json').read_text(encoding='utf-8'))
    assert len(d['ofertas']) == 1 and d['sem_voo'] == []


def test_rota_oculta_some_da_pagina_mas_fica_no_csv(pasta):
    (pasta / 'rotas.json').write_text('{"rotas": [{"id": "jpa", "ativa": false, "oculta": true}]}', encoding='utf-8')
    gravar(pasta, [linha('2026-12-20', '2027-01-21', 900, rota='jpa'), linha('2026-12-28', '2027-03-10', 5000)])
    r.publicar([GUA], {'ultimo': {}}, AGORA, 0, 90, {'rotas': []})
    d = json.loads((pasta / 'precos-extra.json').read_text(encoding='utf-8'))
    assert list(d['serie']) == ['gua'] and {o['rota'] for o in d['ofertas']} == {'gua'}
    assert 'jpa' in (pasta / 'historico.csv').read_text(encoding='utf-8')


def test_republicar_nao_usa_internet_e_mantem_a_data_da_coleta(pasta, monkeypatch):
    monkeypatch.setattr(r, 'http_json', lambda *a: pytest.fail('usou internet'))
    (pasta / 'rotas.json').write_text(json.dumps({'rotas': [GUA]}), encoding='utf-8')
    (pasta / 'estado.json').write_text(json.dumps({'ultimo': {'gua|2027-03-10|2027-03-20': AGORA.isoformat()}}), encoding='utf-8')
    (pasta / 'precos-extra.json').write_text('{"saldo": 124}', encoding='utf-8')
    gravar(pasta, [linha('2026-12-28', '2027-03-10', 5000)])
    r.republicar()
    d = json.loads((pasta / 'precos-extra.json').read_text(encoding='utf-8'))
    assert d['atualizado'] == AGORA.isoformat() and d['saldo'] == 124 and d['proxima'].startswith('2027-01-02')
