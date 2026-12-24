# AreiaVermelha · Estação meteorológica ISOPAU402

Dashboard autoral de temperatura, sensação térmica, chuva, vento, calmaria e previsão para cinco dias. O gráfico radial usa escala de raiz quadrada com domínio calculado a partir do histórico. O horário é America/Sao_Paulo.

## Publicar no GitHub Pages (plano gratuito, repositório público)

1. Descompacte este pacote. Os arquivos `.github/workflows/publish.yml` e `.gitignore` precisam acompanhar os demais arquivos (alguns sistemas ocultam pastas que começam com ponto).
2. Crie o repositório público `nazareno/tempo-cayowaa` e envie o conteúdo da pasta descompactada à branch `main`. Não envie uma chave em arquivo ou texto público.
3. No repositório, escolha **Settings → Secrets and variables → Actions → New repository secret**. Nome: `WU_API_KEY`. Valor: a sua chave de API do Weather Underground. Recomenda-se gerar uma nova chave antes de publicar e revogar a antiga, se necessário.
4. Em **Settings → Pages → Build and deployment → Source**, selecione **GitHub Actions**.
5. Em **Actions**, escolha **Atualizar e publicar AreiaVermelha**, clique **Run workflow** e selecione `main`. Confirme o status do job `deploy`.
6. Quando o deploy concluir, o endereço esperado é **https://nazareno.github.io/tempo-cayowaa/**. O endereço exato estará na saída do job/deployment.

### Se preferir o terminal (GitHub CLI)

Instale e autentique o GitHub CLI (`gh auth login`) com sua conta. Na pasta descompactada:

```bash
git init -b main
git add .
git commit -m "Dashboard AreiaVermelha"
gh repo create nazareno/tempo-cayowaa --public --source=. --remote=origin --push
gh secret set WU_API_KEY -R nazareno/tempo-cayowaa
```

O último comando solicita a chave de forma interativa. Configure Pages e execute manualmente o workflow conforme os passos anteriores. A execução automática de um primeiro push pode falhar se o segredo ou Pages ainda não estiverem configurados; rode novamente após configurar.

## Como funciona

- `.github/workflows/publish.yml`: executa nos minutos 7, 22, 37 e 52 de cada hora, além de execução manual e alterações de código na branch `main`; GitHub pode atrasar as execuções agendadas.
- `scripts/update.py`: consulta os últimos sete dias, previsões e, quando necessário, intervalos históricos ausentes (até 31 dias por chamada). Atualiza o histórico de dias encerrados e gera `dist/index.html`.
- `data/archive.json`: arquivo de histórico diário e horário desde 14/12/2026 (primeiro registro localizado na consulta de janeiro de 2025 em diante); o pacote inicia com os registros reais recuperados. O workflow mantém esse arquivo versionado no repositório. Dados de hoje e previsão são gerados por execução, não gravados no arquivo histórico.
- `dashboard.template.html`: layout, interações, seleção de período e gráfico radial. A versão publicada é construída a partir de dados, não possui a chave da API e não consulta a API do Weather Underground diretamente.
- O site é estático e alimentado por uma rotina automática; se a API falhar, o workflow falha sem substituir a última publicação bem-sucedida. A hora da última consulta aparece no cabeçalho.

A coleta tem aproximadamente três chamadas à API por execução (cerca de 288 por dia com 15 minutos), mais chamadas ocasionais para histórico faltante; verifique as cotas da sua chave de contribuidor. Se necessário, reduza a frequência alterando o cron. O uso de GitHub Pages gratuito exige repositório público; tanto os dados incorporados à página quanto o histórico versionado serão públicos. Verifique também as condições de uso do serviço meteorológico ao publicar os dados, especialmente as previsões.

## Testar localmente (Python 3, sem dependências externas)

Defina `WU_API_KEY` no ambiente sem gravá-la no repositório e execute:

```bash
python3 scripts/update.py
python3 -m http.server 8000 --directory dist
```

Abra `http://localhost:8000/`. O script não registra URLs contendo a chave. Não compartilhe logs que possam conter credenciais de outros programas. Os dados com QC sinalizado são mantidos e identificados nos detalhes, sem preencher lacunas ausentes.
