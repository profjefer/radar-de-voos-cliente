#!/usr/bin/env python3
"""Radar de Voos - cliente extra (SerpApi / Google Flights).

Consulta poucas combinacoes de datas por execucao (a cota gratuita e de 250/mes e e
compartilhada com o cliente da universidade), guarda TODO o historico em historico.csv
e gera precos-extra.json no mesmo formato do precos-automaticos.json lido pela pagina.

Uso:  python radar_extra.py            (uma rodada normal)
      python radar_extra.py --simular  (mostra o que consultaria, sem gastar cota)
      python radar_extra.py --saldo    (so mostra o saldo da conta, nao gasta cota)
      python radar_extra.py --republicar  (refaz precos-extra.json depois de mudar rotas.json, sem consultar nada)
Somente biblioteca padrao do Python 3.9+.
"""
import csv, datetime as dt, json, os, statistics, sys, urllib.parse, urllib.request

AQUI = os.path.dirname(os.path.abspath(__file__))
P = lambda nome: os.path.join(AQUI, nome)
UTC = dt.timezone.utc
MAX_CONEXAO = 240   # minutos: nenhuma conexao (escala) pode passar de 4 horas
JANELA_REF, MIN_DIAS_REF = 45, 5  # 'preco normal' = mediana dos ultimos 45 dias (precisa de 5 dias de historico)


def ler_env():
    env = {}
    try:
        with open(P('.env'), encoding='utf-8') as f:
            for linha in f:
                linha = linha.strip()
                if linha and not linha.startswith('#') and '=' in linha:
                    k, v = linha.split('=', 1)
                    env[k.strip()] = v.strip().strip('"').strip("'")
    except FileNotFoundError:
        pass
    env.update({k: v for k, v in os.environ.items() if k in ('SERPAPI_KEY', 'LIMITE_MENSAL', 'POR_RODADA', 'RESERVA', 'SO_ROTAS')})
    return env


def ler_json(nome, padrao):
    try:
        with open(P(nome), encoding='utf-8') as f:
            return json.load(f)
    except FileNotFoundError:
        return padrao


def gravar_json(nome, dados):
    tmp = P(nome + '.tmp')
    with open(tmp, 'w', encoding='utf-8') as f:
        json.dump(dados, f, ensure_ascii=False, indent=1)
    os.replace(tmp, P(nome))


def http_json(url, params):
    req = urllib.request.Request(url + '?' + urllib.parse.urlencode(params), headers={'User-Agent': 'radar-de-voos/1.0'})
    try:
        with urllib.request.urlopen(req, timeout=90) as r:
            return json.load(r)
    except urllib.error.HTTPError as e:
        try:
            return json.load(e)
        except Exception:
            return {'error': f'HTTP {e.code}'}


def saldo(chave):
    """Consulta a conta (nao gasta cota)."""
    d = http_json('https://serpapi.com/account.json', {'api_key': chave})
    if 'error' in d:
        raise SystemExit('SerpApi recusou a chave: ' + d['error'])
    return d.get('total_searches_left', d.get('plan_searches_left'))


def candidatos(rota, hoje):
    ini = dt.date.fromisoformat(rota['inicio'])
    fim = dt.date.fromisoformat(rota['fim'])
    passo = max(1, int(rota.get('passo', 1)))
    d = max(ini, hoje + dt.timedelta(days=int(rota.get('antecedencia_min', 2))))  # viagem longa nao se compra na vespera
    if rota.get('trecho'):  # so ida (um trecho avulso): uma data por passo, sem volta
        while d <= fim:
            yield d.isoformat(), ''
            d += dt.timedelta(days=passo)
        return
    if d > ini and passo > 1:  # mantem o alinhamento da grade de datas
        d = ini + dt.timedelta(days=-(-(d - ini).days // passo) * passo)
    while d <= fim:
        for n in range(rota['min'], rota['max'] + 1):
            volta = (d + dt.timedelta(days=n)).isoformat()
            if rota.get('volta_em', volta) == volta and volta >= rota.get('volta_min', volta):  # dia exato / primeiro dia da volta
                yield d.isoformat(), volta
        d += dt.timedelta(days=passo)


INTERVALO_DIAS = 4   # uma coleta a cada 4 dias (poupa a cota)
HORA_COLETA_UTC = (8, 15)   # 05:15 em Brasilia; o GitHub costuma atrasar algumas horas
JANELA_USO = 14  # dias usados para dividir a cota entre as rotas


def uso_recente(estado, rid, agora):
    """Quantas consultas a rota recebeu nos ultimos JANELA_USO dias."""
    lim = agora - dt.timedelta(days=JANELA_USO)
    return sum(1 for t in estado.get('consultas', {}).get(rid, []) if dt.datetime.fromisoformat(t) >= lim)


def registrar_consulta(estado, rid, agora):
    lim = agora - dt.timedelta(days=JANELA_USO)
    lst = [t for t in estado.setdefault('consultas', {}).get(rid, []) if dt.datetime.fromisoformat(t) >= lim]
    estado['consultas'][rid] = lst + [agora.isoformat()]


def escolher(rotas, estado, quantos, hoje, agora):
    """1) Divide a cota entre as rotas na proporcao do 'peso' (a rota com menos consultas recentes
    por unidade de peso e a proxima a ser atendida); 2) dentro da rota, pega a combinacao de datas
    nunca vista ou ha mais tempo sem consulta, preferindo datas proximas e a data 'preferida'."""
    ultimo = estado.setdefault('ultimo', {})
    if 'consultas' not in estado:  # estado antigo: reconstroi o uso a partir das ultimas consultas
        estado['consultas'] = {}
        for k, v in ultimo.items():
            estado['consultas'].setdefault(k.split('|')[0], []).append(v)
    por_rota = {}
    for r in rotas:
        ops = []
        for ida, volta in candidatos(r, hoje):
            chave = f"{r['id']}|{ida}|{volta}"
            visto = ultimo.get(chave)
            horas = None if not visto else (agora - dt.datetime.fromisoformat(visto)).total_seconds() / 3600
            if horas is not None and horas < r.get('min_horas', 20):  # nunca repete a mesma combinacao no mesmo dia
                continue
            proximidade = 1 + 1 / (1 + (dt.date.fromisoformat(ida) - hoje).days / 30)  # datas proximas mudam mais
            if r.get('preferida'):  # data desejada vem primeiro; vizinhas logo depois
                proximidade *= 1 + 2 / (1 + abs((dt.date.fromisoformat(ida) - dt.date.fromisoformat(r['preferida'])).days))
            # nunca consultada vem antes de qualquer outra; depois, a mais antiga (ponderada pela proximidade)
            ops.append([(horas is None, (horas or 0) * proximidade, proximidade), r, ida, volta, chave])
        if ops:
            ops.sort(key=lambda o: o[0], reverse=True)
            por_rota[r['id']] = ops
    uso = {rid: uso_recente(estado, rid, agora) for rid in por_rota}
    peso = {r['id']: max(0.1, float(r.get('peso', 1))) for r in rotas}
    escolhidas = []
    while por_rota and len(escolhidas) < quantos:
        rid = min(por_rota, key=lambda i: ((uso[i] + 0.5) / peso[i], -peso[i]))
        escolhidas.append(por_rota[rid].pop(0))
        uso[rid] += 1
        if not por_rota[rid]:
            del por_rota[rid]
    return escolhidas


def consultar(chave, rota, ida, volta):
    d = http_json('https://serpapi.com/search.json', {
        'engine': 'google_flights', 'api_key': chave, 'type': 2 if rota.get('trecho') else 1,  # 2 = so ida
        'departure_id': ','.join(rota['origens']), 'arrival_id': ','.join(rota['destinos']),
        'outbound_date': ida, **({} if rota.get('trecho') else {'return_date': volta}),
        'currency': 'BRL', 'hl': 'pt', 'gl': 'br', 'adults': 1, 'travel_class': 1,
        'layover_duration': f'30,{MAX_CONEXAO}',  # o Google ja filtra conexoes longas (ida e volta)
        'deep_search': 'true',                    # mesmos resultados do site do Google Voos (mais lento, mesmo custo)
    })
    if 'error' in d:
        # o Google usa mais de uma frase para 'sem voos'; se virar falha, a mesma data volta em toda rodada
        if any(t in d['error'].lower() for t in ('no results', "hasn't returned any results")):
            return [], {}, None
        raise RuntimeError(d['error'])
    melhores = {}
    for grupo in ('best_flights', 'other_flights'):
        for it in d.get(grupo) or []:
            trechos = it.get('flights') or []
            if not trechos or not isinstance(it.get('price'), (int, float)):
                continue
            esperas = [l.get('duration') or 0 for l in it.get('layovers') or []]
            if any(e > MAX_CONEXAO for e in esperas):  # confere de novo do nosso lado
                continue
            org = trechos[0]['departure_airport']['id']
            dst = trechos[-1]['arrival_airport']['id']
            cias = sorted({t.get('airline', '') for t in trechos if t.get('airline')})
            oferta = {'origem': org, 'destino': dst, 'tarifa': float(it['price']), 'ida': ida, 'volta': volta,
                      'cia': ' + '.join(cias), 'paradas': len(trechos) - 1,
                      'duracao_min': it.get('total_duration'), 'conexao_max_min': max(esperas, default=0)}
            k = (org, dst)
            if k not in melhores or oferta['tarifa'] < melhores[k]['tarifa']:
                melhores[k] = oferta
    pi = d.get('price_insights') or {}
    return list(melhores.values()), pi, (d.get('search_metadata') or {}).get('google_flights_url')


CAMPOS = ['consultado', 'rota', 'origem', 'destino', 'ida', 'volta', 'tarifa', 'cia', 'paradas',
          'duracao_min', 'nivel_preco', 'tipico_min', 'tipico_max', 'fonte', 'conexao_max_min', 'filtro_conexao', 'tipo']  # tipo: ida_volta | ida | volta
UNI_URLS = ['https://docs.ufpr.br/~jefer/radarvoos/precos-automaticos.json',   # pasta nova (nov/2026)
            'https://docs.ufpr.br/~jefer/precos-automaticos.json']
UNI_URL = UNI_URLS[0]


def migrar_csv():
    """Atualiza o cabecalho de historicos antigos (colunas novas ficam vazias)."""
    if not os.path.exists(P('historico.csv')):
        return
    with open(P('historico.csv'), encoding='utf-8') as f:
        leitor = csv.DictReader(f)
        linhas = list(leitor)
        cab = leitor.fieldnames or []
    if cab and cab != CAMPOS:
        with open(P('historico.csv'), 'w', newline='', encoding='utf-8') as f:
            w = csv.DictWriter(f, fieldnames=CAMPOS)
            w.writeheader()
            for l in linhas:
                w.writerow({**{c: l.get(c) for c in CAMPOS}, 'fonte': l.get('fonte') or 'extra', 'tipo': l.get('tipo') or 'ida_volta'})


def importar_universidade(w, vistos):
    """Copia para o historico os precos publicados pelo cliente da universidade (sem gastar cota)."""
    uni, erro = None, None
    for url in UNI_URLS:
        try:
            req = urllib.request.Request(url, headers={'User-Agent': 'radar-de-voos/1.0'})
            with urllib.request.urlopen(req, timeout=60) as r:
                uni = json.load(r)
            break
        except Exception as e:
            erro = e
    if uni is None:
        e = erro
        print('Aviso: nao consegui ler o JSON da universidade:', e, '- usando a ultima copia salva.')
        return ler_json('universidade-cache.json', None)
    gravar_json('universidade-cache.json', {'rotas': uni.get('rotas', []), 'atualizado': uni.get('atualizado')})
    novos = 0
    for o in uni.get('ofertas', []):
        k = (o.get('consultado', ''), o.get('rota', ''), o.get('origem'), o.get('destino'), o.get('ida'), o.get('volta'))
        if k in vistos or not o.get('consultado'):
            continue
        vistos.add(k)
        w.writerow({'consultado': o['consultado'], 'rota': o.get('rota', ''), 'origem': o['origem'], 'destino': o['destino'],
                    'ida': o['ida'], 'volta': o['volta'], 'tarifa': o['tarifa'], 'fonte': 'universidade'})
        novos += 1
    print(f'Universidade: {novos} precos novos copiados para o historico.')
    return uni


def main():
    if '--republicar' in sys.argv:
        republicar()
        return
    env = ler_env()
    chave = env.get('SERPAPI_KEY', '')
    if not chave or 'cole_sua_chave' in chave:
        raise SystemExit('Coloque a chave da SerpApi no arquivo .env (SERPAPI_KEY=...).')
    rotas = [r for r in ler_json('rotas.json', {})['rotas'] if r.get('ativa', True)]  # ativa:false = so guarda o historico
    so = [x.strip() for x in os.environ.get('SO_ROTAS', '').split(',') if x.strip()]
    if so:  # rodada manual so com algumas rotas (ex.: SO_ROTAS=jpa)
        rotas = [r for r in rotas if r['id'] in so]
    estado = ler_json('estado.json', {})
    estado.setdefault('ultimo', {})
    agora = dt.datetime.now(UTC).replace(microsecond=0)
    hoje = agora.date()
    mes = agora.strftime('%Y-%m')
    if estado.get('mes') != mes:
        estado['mes'], estado['gastas_mes'] = mes, 0
    if '--se-preciso' in sys.argv and estado.get('ultimo'):
        # o GitHub acorda todo dia (com atraso de horas), mas so coleta se ja passou o intervalo
        ult = max(dt.datetime.fromisoformat(v) for v in estado['ultimo'].values())
        if (agora - ult).total_seconds() < (INTERVALO_DIAS * 24 - 6) * 3600:
            print('Ultima coleta em', ult.isoformat(), f'- o intervalo e de {INTERVALO_DIAS} dias, nada a fazer.')
            return
    if estado.get('filtro_conexao') != MAX_CONEXAO:  # filtro novo/alterado: todas as datas voltam a ser 'nunca vistas'
        estado['ultimo'], estado['consultas'], estado['filtro_conexao'] = {}, {}, MAX_CONEXAO

    restante = saldo(chave)
    print(f'Saldo da conta SerpApi: {restante} consultas.')
    if '--saldo' in sys.argv:
        return
    limite = int(env.get('LIMITE_MENSAL', 120))
    por_rodada = int(env.get('POR_RODADA', 3))
    reserva = int(env.get('RESERVA', 15))  # deixa folga para o cliente da universidade
    quantos = max(0, min(por_rodada, limite - estado['gastas_mes'], (restante or 0) - reserva))
    escolhidas = escolher(rotas, estado, quantos, hoje, agora)
    if '--simular' in sys.argv:
        for _, r, ida, volta, _ in escolhidas:
            print(f"consultaria {r['id']}: {','.join(r['origens'])} -> {','.join(r['destinos'])} {ida}" + (f' a {volta}' if volta else ' (so ida)'))
        return

    migrar_csv()
    vistos = set()
    if os.path.exists(P('historico.csv')):
        with open(P('historico.csv'), encoding='utf-8') as f:
            for l in csv.DictReader(f):
                vistos.add((l['consultado'], l['rota'], l['origem'], l['destino'], l['ida'], l['volta']))
    novo_csv = not os.path.exists(P('historico.csv'))
    falhas = 0
    with open(P('historico.csv'), 'a', newline='', encoding='utf-8') as f:
        w = csv.DictWriter(f, fieldnames=CAMPOS)
        if novo_csv:
            w.writeheader()
        uni = importar_universidade(w, vistos)
        for _, r, ida, volta, k in escolhidas:
            try:
                ofertas, pi, link = consultar(chave, r, ida, volta)
            except Exception as e:  # rede, cota, etc.: segue com as outras
                falhas += 1
                print(f"FALHA {r['id']} {ida}: {e}")
                continue
            estado['gastas_mes'] += 1
            estado['ultimo'][k] = agora.isoformat()
            registrar_consulta(estado, r['id'], agora)
            faixa = pi.get('typical_price_range') or [None, None]
            for o in ofertas:
                w.writerow({'consultado': agora.isoformat(), 'rota': r['id'], **{c: o.get(c) for c in CAMPOS[2:10]},
                            'nivel_preco': pi.get('price_level'), 'tipico_min': faixa[0], 'tipico_max': faixa[-1],
                            'fonte': 'extra', 'conexao_max_min': o.get('conexao_max_min'), 'filtro_conexao': MAX_CONEXAO,
                            'tipo': r.get('trecho') or 'ida_volta'})
            if not ofertas:
                w.writerow({'consultado': agora.isoformat(), 'rota': r['id'], 'ida': ida, 'volta': volta, 'fonte': 'extra',
                            'filtro_conexao': MAX_CONEXAO, 'tipo': r.get('trecho') or 'ida_volta'})
            resumo = ', '.join(f"{o['origem']} R$ {o['tarifa']:.0f}" for o in sorted(ofertas, key=lambda o: o['tarifa'])) or 'sem voos'
            print(f"{r['id']} {ida}" + (f' a {volta}' if volta else '') + f': {resumo}')

    gastas = len(escolhidas) - falhas
    config = {'por_rodada': por_rodada, 'limite_mensal': limite, 'gastas_mes': estado['gastas_mes'], 'intervalo_dias': INTERVALO_DIAS}
    publicar(rotas, estado, agora, falhas, (restante or 0) - gastas, uni, config)
    gravar_json('estado.json', estado)


def republicar():
    """Refaz a pagina de dados com as rotas atuais, sem internet e sem gastar cota; a data continua a da ultima coleta."""
    estado = ler_json('estado.json', {})
    anterior = ler_json('precos-extra.json', {})
    rotas = [r for r in ler_json('rotas.json', {})['rotas'] if r.get('ativa', True)]
    ultima = dt.datetime.fromisoformat(max(estado['ultimo'].values()))
    publicar(rotas, estado, ultima, anterior.get('falhas', 0), anterior.get('saldo'), None, anterior.get('config'))


def ocultas():
    """Rotas marcadas com 'oculta': true em rotas.json (rota encerrada)."""
    return {r['id'] for r in ler_json('rotas.json', {}).get('rotas', []) if r.get('oculta')}


def valida(l):
    """Precos deste cliente so valem se foram coletados com o filtro de conexao atual (ou mais rigoroso)."""
    if (l.get('fonte') or 'extra') != 'extra':
        return True  # universidade: ainda nao informa as conexoes
    try:
        return 0 < int(l.get('filtro_conexao') or 0) <= MAX_CONEXAO and int(float(l.get('conexao_max_min') or 0)) <= MAX_CONEXAO
    except ValueError:
        return False


# Ajustes aplicados as rotas do cliente da universidade (config em rotas.json > ajustes_universidade):
#  excluir_origens: aeroportos de saida ignorados (ex.: IGR nas viagens nacionais do Nordeste)
#  ocultar_destinos: destinos ignorados (ex.: JPA, que ja tem rota propria)
#  separar_destinos: cada cidade vira um destino proprio (ex.: Nordeste -> Salvador, Recife, Fortaleza...)
CIDADE_AERO = {'AEP': 'BUE', 'EZE': 'BUE', 'GRU': 'SAO', 'CGH': 'SAO', 'VCP': 'SAO'}
NOME_IATA = {'SSA': 'Salvador', 'REC': 'Recife', 'FOR': 'Fortaleza', 'NAT': 'Natal', 'MCZ': 'Maceió',
             'JPA': 'João Pessoa', 'AJU': 'Aracaju', 'BUE': 'Buenos Aires'}


def ajustes():
    return ler_json('rotas.json', {}).get('ajustes_universidade', {})


def rota_ajustada(l, aj):
    """Devolve a rota (ja separada por cidade, se for o caso) ou None se a linha deve ser ignorada."""
    a = aj.get(l.get('rota'), {})
    if l.get('origem') in a.get('excluir_origens', []) or l.get('destino') in a.get('ocultar_destinos', []):
        return None
    if a.get('separar_destinos') and l.get('destino'):
        return l['rota'] + ':' + CIDADE_AERO.get(l['destino'], l['destino'])
    return l.get('rota')


def ler_historico():
    try:
        with open(P('historico.csv'), encoding='utf-8') as f:
            linhas = [l for l in csv.DictReader(f) if l.get('tarifa') and valida(l)]
    except FileNotFoundError:
        return []
    aj, fora = ajustes(), ocultas()
    saida = []
    for l in linhas:
        if l.get('rota') in fora:
            continue
        r = rota_ajustada(l, aj)
        if r:
            l['rota'] = r
            saida.append(l)
    linhas = saida
    linhas.sort(key=lambda l: l['consultado'])
    return linhas


def ler_sem_voo():
    """Ultima consulta sem nenhum voo de cada combinacao de datas: {(rota, ida, volta): consultado}."""
    try:
        with open(P('historico.csv'), encoding='utf-8') as f:
            linhas = [l for l in csv.DictReader(f) if not l.get('tarifa') and l.get('ida')]
    except FileNotFoundError:
        return {}
    vazias = {}
    for l in linhas:
        k = (l['rota'], l['ida'], l['volta'] or '')
        vazias[k] = max(l['consultado'], vazias.get(k, ''))
    return vazias


def serie_por_mes(linhas):
    """Serie diaria separada por mes da ida e so com precos deste robo: {rota: {'AAAA-MM': pontos}}.
    Comparar janeiro com marco, ou os precos dos dois robos, dava 'acima do normal' sem ser verdade."""
    grupos = {}
    for l in linhas:
        if (l.get('fonte') or 'extra') == 'extra':
            grupos.setdefault((l['rota'], l['ida'][:7]), []).append(l)
    saida = {}
    for (rid, mes), ls in grupos.items():
        saida.setdefault(rid, {})[mes] = melhor_por_dia(ls)[rid]
    return saida


def melhor_por_dia(linhas, validade=21):
    """Para cada rota e cada dia: o menor preco conhecido naquele dia, usando a observacao mais
    recente de cada combinacao de datas (vista nos ultimos `validade` dias e com ida ainda futura)."""
    por_rota = {}
    for l in linhas:
        por_rota.setdefault(l['rota'], []).append(l)
    serie = {}
    for rid, ls in por_rota.items():
        atual, pos, s = {}, 0, []
        for d in sorted({l['consultado'][:10] for l in ls}):
            while pos < len(ls) and ls[pos]['consultado'][:10] <= d:
                l = ls[pos]
                atual[(l['origem'], l['destino'], l['ida'], l['volta'])] = l
                pos += 1
            lim = (dt.date.fromisoformat(d) - dt.timedelta(days=validade)).isoformat()
            vivos = [l for l in atual.values() if l['ida'] > d and l['consultado'][:10] >= lim]
            if vivos:
                b = min(vivos, key=lambda l: float(l['tarifa']))
                s.append({'dia': d, 'preco': float(b['tarifa']), 'origem': b['origem'], 'destino': b['destino'],
                          'ida': b['ida'], 'volta': b['volta'], 'fonte': b.get('fonte') or 'extra'})
        serie[rid] = s
    return serie


def brl(v):
    return 'R$ ' + f'{v:,.0f}'.replace(',', '.')


def referencia(pontos, dia):
    """Preco normal da rota ate 'dia' (exclusive), a partir dos melhores precos diarios dos ultimos JANELA_REF dias."""
    lim = (dt.date.fromisoformat(dia) - dt.timedelta(days=JANELA_REF)).isoformat()
    precos = [p['preco'] for p in pontos if lim <= p['dia'] < dia]
    if len(precos) < MIN_DIAS_REF:
        return {'dias': len(precos)}
    normal = statistics.median(precos)
    p25 = statistics.quantiles(precos, n=4, method='inclusive')[0]
    return {'dias': len(precos), 'normal': round(normal), 'bom': round(min(p25, normal * 0.95)),
            'minimo': round(min(precos)), 'maximo': round(max(precos))}


def comparaveis(a, b):
    """Dois pontos da serie so mostram queda se forem do mesmo robo e do mesmo mes de viagem."""
    return a.get('fonte') == b.get('fonte') and a['ida'][:7] == b['ida'][:7]


def gerar_alertas(serie, tetos, nomes, agora, por_mes=None):
    """Recalcula os alertas de todos os dias: bom preco (abaixo do normal aprendido), queda, menor preco ja
    visto e, se a rota tiver 'limite' manual, entrou no limite. Mantem o horario dos alertas ja conhecidos."""
    antigos = {(a['dia'], a['rota'], a['tipo']): a.get('quando') for a in ler_json('alertas.json', [])}
    alertas, ja = [], set()
    for rid, serie_rota in serie.items():
      for i in range(len(serie_rota)):  # percorre todos os dias: alertas antigos tambem entram (sem repetir)
        s = serie_rota[:i + 1]
        b = s[-1]
        hoje = b['dia']
        ant = s[-2] if len(s) > 1 else None
        nome = nomes.get(rid, rid)
        onde = f"saindo de {b['origem']}, {b['ida'][8:10]}/{b['ida'][5:7]}" + (f" a {b['volta'][8:10]}/{b['volta'][5:7]}" if b['volta'] else ', só ida')
        novos = []
        teto = tetos.get(rid)
        if teto and b['preco'] <= teto and (not ant or ant['preco'] > teto):
            novos.append(('orcamento', f"{nome}: {brl(b['preco'])}, dentro do limite de {brl(teto)} ({onde})."))
        ref = referencia((por_mes or {}).get(rid, {}).get(b['ida'][:7], []), hoje)
        if ref.get('bom') and b['preco'] <= ref['bom'] and (not ant or ant['preco'] > ref['bom']):
            pct = (1 - b['preco'] / ref['normal']) * 100
            novos.append(('bom', f"{nome}: {brl(b['preco'])} é um bom preço, {pct:.0f}% abaixo do normal de {brl(ref['normal'])} para esse mês ({onde})."))
        if ant and comparaveis(ant, b) and b['preco'] <= ant['preco'] * 0.97:
            pct = (1 - b['preco'] / ant['preco']) * 100
            novos.append(('queda', f"{nome}: caiu {brl(ant['preco'] - b['preco'])} ({pct:.0f}%) e chegou a {brl(b['preco'])} ({onde})."))
        anteriores = [x['preco'] for x in s[:-1]]
        if len(anteriores) >= 3 and b['preco'] < min(anteriores):
            novos.append(('recorde', f"{nome}: {brl(b['preco'])} é o menor preço já registrado ({onde})."))
        for tipo, msg in novos:
            k = (hoje, rid, tipo)
            if k not in ja:
                ja.add(k)
                quando = antigos.get(k) or (agora.isoformat() if hoje == agora.date().isoformat() else hoje + 'T12:00:00+00:00')
                alertas.append({'quando': quando, 'dia': hoje, 'rota': rid, 'tipo': tipo, 'mensagem': msg, 'preco': b['preco']})
                if k not in antigos:
                    print('ALERTA', msg)
    alertas = sorted(alertas, key=lambda a: a['dia'])[-300:]
    gravar_json('alertas.json', alertas)
    return alertas


def publicar(rotas, estado, agora, falhas, saldo_final, uni=None, config=None):
    """Monta precos-extra.json: ofertas atuais deste cliente + historico diario e alertas de TODOS os destinos."""
    hoje = agora.date().isoformat()
    linhas = ler_historico()
    ultimas = {}
    for l in linhas:
        if (l.get('fonte') or 'extra') == 'extra':
            ultimas[(l['rota'], l['origem'], l['destino'], l['ida'], l['volta'])] = l
    vazias = ler_sem_voo()
    ofertas = []
    for (rid, org, dst, ida, volta), l in ultimas.items():
        rid = rid.split(':')[0]   # nordeste:SSA -> nordeste (a pagina separa por cidade com os 'ajustes')
        r_ = next((x for x in rotas if x['id'] == rid), None)
        if r_ is None or ida <= hoje or not (r_['inicio'] <= ida <= r_['fim']):  # fora da janela atual da rota
            continue
        if vazias.get((rid, ida, volta), '') > l['consultado']:  # a consulta mais nova nao achou voo: o preco caducou
            continue
        o = {'origem': org, 'destino': dst, 'tarifa': float(l['tarifa']), 'ida': ida, 'volta': volta,
             'consultado': l['consultado'], 'rota': rid, 'cia': l.get('cia') or '',
             'paradas': int(l['paradas']) if (l.get('paradas') or '').isdigit() else None}
        if r_.get('trecho'):
            o['trecho'] = r_['trecho']
        if (l.get('conexao_max_min') or '').replace('.', '', 1).isdigit():
            o['conexao_max_min'] = int(float(l['conexao_max_min']))
        if l.get('nivel_preco'):
            o['nivel'] = l['nivel_preco']
        ofertas.append(o)
    ofertas.sort(key=lambda o: o['tarifa'])

    anterior = ler_json('precos-extra.json', {})
    min_ant = {}
    for r in rotas:
        prev = [o['tarifa'] for o in anterior.get('ofertas', []) if o.get('rota') == r['id']]
        if prev:
            min_ant[r['id']] = min(prev)
    rotas_pub = []
    for r in rotas:
        pares = sum(1 for _ in candidatos(r, agora.date()))
        recentes = sum(1 for k, v in estado.get('ultimo', {}).items() if k.startswith(r['id'] + '|')
                       and (agora - dt.datetime.fromisoformat(v)).days < 15)
        rotas_pub.append({k: r[k] for k in ('id', 'nome', 'origens', 'destinos', 'inicio', 'fim', 'min', 'max', 'trecho') if k in r}
                         | ({'limite': r['limite']} if r.get('limite') else {})
                         | {'cobertura': {'pares': pares, 'com_preco_recente': min(recentes, pares)}})

    serie = melhor_por_dia(linhas)
    tetos = {r['id']: r.get('limite') for r in rotas}  # so existe se voce definir um 'limite' em rotas.json
    nomes = {r['id']: r['nome'] for r in rotas}
    nomes.update({'bue': 'Buenos Aires', 'nordeste': 'Nordeste', 'gua': 'Guatemala'})   # se a universidade estiver fora do ar
    for r in (uni or ler_json('universidade-cache.json', {}) or {}).get('rotas', []):
        nomes.setdefault(r['id'], r.get('nome', r['id']))
    for k in serie:
        if ':' in k:
            base, cid = k.split(':', 1)
            nomes[k] = NOME_IATA.get(cid, cid) + ' (' + nomes.get(base, base) + ')'
    amanha = (agora.date() + dt.timedelta(days=1)).isoformat()
    referencias = {rid: referencia(s, amanha) for rid, s in serie.items()}
    por_mes = serie_por_mes(linhas)
    referencias_mes = {rid: {mes: referencia(s, amanha) for mes, s in meses.items() if mes >= hoje[:7]} for rid, meses in por_mes.items()}
    com_preco = {(o['rota'], o['ida'], o['volta']) for o in ofertas}
    ids = {r['id'] for r in rotas}
    sem_voo = [{'rota': k[0], 'ida': k[1], 'volta': k[2], 'consultado': v} for k, v in sorted(vazias.items())
               if k[0] in ids and k[1] > hoje and k not in com_preco]
    alertas = gerar_alertas(serie, tetos, nomes, agora, por_mes)
    proxima = agora.replace(hour=HORA_COLETA_UTC[0], minute=HORA_COLETA_UTC[1], second=0)
    while (proxima - agora).total_seconds() < (INTERVALO_DIAS * 24 - 6) * 3600:
        proxima += dt.timedelta(days=1)
    gravar_json('precos-extra.json', {
        'versao': 1, 'moeda': 'BRL', 'fonte': 'extra', 'atualizado': agora.isoformat(),
        'rotas': rotas_pub, 'ofertas': ofertas, 'falhas': falhas, 'anteriorMinimo': min_ant, 'saldo': saldo_final,
        'serie': serie, 'alertas': alertas[-60:], 'proxima': proxima.isoformat(),
        'referencias': referencias, 'referencias_mes': referencias_mes, 'sem_voo': sem_voo, 'config': config or {}, 'conexao_max_min': MAX_CONEXAO, 'ajustes': ajustes(),
    })
    print(f'precos-extra.json: {len(ofertas)} ofertas, historico de {len(serie)} destinos, {len(alertas)} alertas.')


if __name__ == '__main__':
    main()
