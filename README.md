# Radar de Voos — cliente extra

Coleta preços de passagens (Google Voos via SerpApi) para as rotas de `rotas.json`,
guarda tudo em `historico.csv` e publica `precos-extra.json`, que a página
https://docs.ufpr.br/~jefer/radarvoos/radar-de-voos.html lê junto com o JSON do cliente da universidade.

- **Rotas:** edite `rotas.json` (janela da ida, noites, prioridade, `limite` de preço, `antecedencia_min` em dias). `ativa: false` pausa a rota e `oculta: true` a tira da página; depois de
  mudar, `python radar_extra.py --republicar` refaz a página sem gastar cota. O histórico fica sempre no `historico.csv`.
- **Avisos:** o robô não manda e-mail nem mensagem; os avisos só aparecem na página.
- **Cota:** a conta SerpApi gratuita tem 250 consultas/mês, compartilhadas com o cliente da
  universidade. Este cliente gasta no máximo `POR_RODADA` por coleta e `LIMITE_MENSAL` por mês. Os valores em uso
  ficam em Settings › Variables › Actions (hoje 7 e 80: perto de 55 consultas por mês; sem elas, o programa usa 3 e 120).
  Ele para sozinho se o saldo da conta cair abaixo de 15.
- **Local:** `python radar_extra.py` (lê a chave do `.env`), `--simular` não gasta cota, `--saldo` só mostra o saldo.
- **Preço normal:** é aprendido por mês da viagem, só com os preços deste robô.
- **Página:** a cópia de trabalho fica em `pagina/`; depois de mudar, envie `radar-de-voos.html` e
  `radar-de-voos-manual.html` ao site.
- **Testes:** `python -m pytest tests -q` (não usa internet nem cota).
- **GitHub Actions:** acorda todo dia às 05:15 (com reserva às 18:40; o GitHub costuma atrasar horas), mas só coleta a cada 4 dias (`INTERVALO_DIAS`); a chave fica em Settings › Secrets › Actions › `SERPAPI_KEY`.
