# Leitura ao vivo da Cayowaá

O site estático continua no GitHub Pages. O cabeçalho consulta `https://tempo-cayowaa-live.nazareno-b98.workers.dev/current` ao abrir, a cada 5 minutos enquanto visível e ao voltar à aba. O histórico e a previsão continuam gerados por `.github/workflows/publish.yml`.

## Configuração do Worker (plano Free)

- Worker: `tempo-cayowaa-live`. Código: `worker.js`, publicado pelo editor Cloudflare.
- Segredo de produção `WU_API_KEY`: chave Weather Underground, nunca no Git nem no HTML.
- Namespace Workers KV `tempo-cayowaa-live`, binding `LIVE_CACHE`. O único registro `current-v1` guarda a última leitura válida e a hora real da última tentativa.
- Cron Trigger: a cada cinco minutos (`*/5 * * * *`). A função `scheduled` verifica o cache; uma consulta HTTP também busca a fonte diretamente se o cache estiver vencido.
- CORS: `https://nazareno.github.io`. Estação fixa `ISOPAU402`; sem parâmetros de acesso à fonte.

Em caso de erro da fonte, o Worker conserva a última leitura (status `fallback`) ou responde 503 se não houver nenhuma. A página não substitui uma medição mais recente por uma mais antiga, nem confunde o horário de consulta com o da observação. O horário no topo é São Paulo.

Para alterar a API, edite o código no repositório e publique a mesma versão no editor Cloudflare. As configurações e o segredo ficam no painel Cloudflare; o deploy do Worker não depende do GitHub Actions.
