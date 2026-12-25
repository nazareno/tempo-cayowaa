# Leitura ao vivo e monitor da Cayowaá

O site estático continua no [GitHub Pages](https://nazareno.github.io/tempo-cayowaa/). O cabeçalho consulta o [endpoint ao vivo](https://tempo-cayowaa-live.nazareno-b98.workers.dev/current) ao abrir, a cada 5 minutos enquanto visível e ao voltar à aba. Histórico e previsão continuam gerados por `.github/workflows/publish.yml`.

## Configuração do Worker (plano Free)

- Worker: `tempo-cayowaa-live`. Código: `worker.js`, publicado pelo editor Cloudflare.
- Segredo de produção `WU_API_KEY`: chave Weather Underground, nunca no Git nem no HTML.
- Namespace Workers KV `tempo-cayowaa-live`, binding `LIVE_CACHE`. `current-v1` guarda a última leitura válida e a hora da última tentativa.
- Cron Trigger: `*/5 * * * *`. Em Settings → Trigger events, adicionar o cron, clicar em **Save** no rodapé e recarregar a página para confirmar que foi persistido. Depois de publicar outra versão, conferir novamente.
- Logs do Worker ativados. CORS: `https://nazareno.github.io`. Estação fixa `ISOPAU402`; sem parâmetros de acesso à fonte.

Em caso de erro do Weather Underground, o Worker conserva a última leitura (`fallback`) ou responde 503 se não houver nenhuma. A página não substitui uma medição mais recente por uma mais antiga. Consultas HTTP revalidam o cache quando vencido, independentemente do cron.

## Monitor independente do GitHub Actions

- [Painel de confiabilidade](https://tempo-cayowaa-live.nazareno-b98.workers.dev/status), [JSON das últimas 24 horas](https://tempo-cayowaa-live.nazareno-b98.workers.dev/status.json) e arquivo diário com `?date=YYYY-MM-DD` (dia civil em São Paulo).
- Cada disparo de 5 minutos registra o horário esperado (`event.scheduledTime`), o início e fim reais, a última tentativa do Weather Underground, a hora da medição, o status da API do GitHub e o horário de geração incorporado no HTML publicado.
- Chaves KV `monitor-v1:AAAA-MM-DD:epochMillis` com retenção de 31 dias. Início da janela de auditoria: 25/12/2026 01h40 (São Paulo). A página considera uma lacuna depois de 10 minutos de tolerância. Ausência de registro pode significar cron não iniciado ou gravação KV não realizada.
- A consulta ao GitHub REST API usa apenas execuções `schedule` da branch `main`, não pushes nem manuais. O cron esperado é `11,26,41,56 * * * *`. Os horários de criação e início são os retornados pela API. Não há identificação do slot cron original na API; comparar contagens por período é uma aproximação, não uma atribuição exata.
- Limiares de apresentação: medição com mais de 15 minutos, gráficos com mais de 45 minutos, monitor sem atualização por mais de 15 minutos. O monitor roda no próprio Worker e independe de uma nova publicação no GitHub. Se o Worker estiver totalmente fora do ar, sua página também pode ficar indisponível.

A consulta e gravação são automáticas; abrir o painel de status não consulta as APIs externas. Para alterar a API, edite o código no repositório e publique a mesma versão no editor Cloudflare. O deploy do Worker não depende do GitHub Actions.
