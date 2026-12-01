# Baixador de Mídia

Programa para Windows com interface escura (CustomTkinter) que baixa **vídeos** (YouTube, X/Twitter, TikTok, Instagram) e **imagens** (link direto, páginas web, posts do Instagram e do X).

## Estrutura

| Arquivo | Função |
|---|---|
| `main.py` | Ponto de entrada |
| `gui.py` | Interface: campo de link, opções, fila/histórico, janela de seleção de imagens |
| `download_manager.py` | Fila de downloads em threads (a interface não trava) |
| `video_downloader.py` | Vídeo/áudio com `yt-dlp` |
| `image_downloader.py` | Imagens com `requests` + `BeautifulSoup` e `gallery-dl` |
| `config.py` | Configurações e histórico em JSON (`%APPDATA%\BaixadorMidia`) |
| `utils.py` | Detecção de plataforma, erros em português, localização do FFmpeg |

## 1. Instalar e rodar

1. Instale o **Python 3.10 ou superior** (python.org). Marque **"Add python.exe to PATH"** no instalador.
2. Abra o terminal (PowerShell) na pasta do projeto:

```powershell
python -m venv venv
venv\Scripts\activate
pip install -r requirements.txt
python main.py
```

## 2. Instalar o FFmpeg (obrigatório para 1080p+ e MP3)

O YouTube entrega vídeo e áudio separados nas melhores qualidades; o FFmpeg junta os dois e converte para MP3.

**Opção A — winget (mais fácil):**

```powershell
winget install Gyan.FFmpeg
```

Feche e abra o terminal/programa de novo. Confira com `ffmpeg -version`.

**Opção B — manual:** baixe o build "release essentials" em gyan.dev/ffmpeg/builds, extraia e adicione a pasta `bin` ao PATH — ou apenas copie `ffmpeg.exe` e `ffprobe.exe` para uma pasta `ffmpeg` ao lado do programa (ou do `.exe`). O programa procura lá automaticamente.

O rodapé do programa mostra se o FFmpeg foi encontrado.

## 3. YouTube: instale também o Deno

O YouTube passou a exigir um runtime JavaScript externo para o yt-dlp (a partir da versão 2025.11.12). O pacote `yt-dlp-ejs` já vem com o `yt-dlp[default]`, mas falta o runtime:

```powershell
winget install DenoLand.Deno
```

Sem ele, alguns vídeos do YouTube podem falhar ou vir sem as melhores qualidades. (Node.js 20+ também funciona como alternativa; o programa tenta usá-lo se não achar o Deno.) Para os outros sites não é necessário.

Mantenha o yt-dlp atualizado — os sites mudam com frequência:

```powershell
pip install -U yt-dlp[default] gallery-dl
```

## 4. Gerar o .exe com PyInstaller

Com o ambiente virtual ativo, na pasta do projeto:

```powershell
pyinstaller --noconsole --onefile --name BaixadorMidia ^
  --collect-all customtkinter ^
  --collect-all yt_dlp ^
  --collect-all yt_dlp_ejs ^
  --collect-all gallery_dl ^
  main.py
```

O executável fica em `dist\BaixadorMidia.exe`.

- **FFmpeg/Deno:** coloque `ffmpeg.exe`, `ffprobe.exe` (e `deno.exe`, se quiser) numa pasta `ffmpeg` **ao lado do .exe** — ou deixe instalados no PATH do Windows. Para embutir dentro do .exe, acrescente `--add-binary "C:\caminho\ffmpeg.exe;." --add-binary "C:\caminho\ffprobe.exe;."` (lembre que redistribuir o FFmpeg tem condições de licença).
- Se o antivírus reclamar do `.exe` (comum em `--onefile`), use `--onedir` no lugar de `--onefile`.
- Se aparecer erro de módulo faltando, rode sem `--noconsole` para ver a mensagem.

## 5. Como usar

1. Cole o link (ou vários, separados por espaço) e clique em **Baixar** (ou Enter). Cada link entra na fila; dois downloads rodam ao mesmo tempo.
2. Modo **Vídeo**: escolha a qualidade, só áudio MP3 e/ou playlist. Para **TikTok** o programa pede a versão sem marca d'água e só usa a com marca se for a única disponível.
3. Modo **Imagens**: cole o link da imagem, de uma página ou de um post do Instagram/X. Com "Escolher imagens antes de baixar" marcado, abre uma janela com miniaturas para marcar o que quer.
4. Cada linha da lista tem **Cancelar**, **Abrir pasta** ou **Repetir**. O histórico é salvo entre uso e uso.
5. Pasta de destino, qualidade e opções ficam salvas em `%APPDATA%\BaixadorMidia\config.json`.

## 6. Limitações e avisos

- **Instagram e X/Twitter** frequentemente exigem login, principalmente para posts com imagens, perfis privados e conteúdo sensível. Use o campo **Login**: escolha o navegador onde você está conectado ou aponte um `cookies.txt`.
  - **Firefox** é a opção mais confiável. O **Chrome/Edge/Brave** recentes criptografam os cookies de um jeito que o yt-dlp muitas vezes não consegue ler no Windows; nesses casos, exporte um `cookies.txt` com uma extensão de navegador.
  - Feche o navegador antes de usar a opção de cookies do navegador (ele pode bloquear o arquivo).
  - Use uma conta secundária: muitos sites limitam ou bloqueiam contas que baixam em volume.
- **Sites mudam sem aviso.** Se um site parar de funcionar, o primeiro passo é atualizar: `pip install -U yt-dlp[default] gallery-dl`.
- **TikTok:** posts só com fotos (slideshows) podem não funcionar no modo Vídeo.
- **Instagram/X (imagens):** a listagem usa a API interna do `gallery-dl`. Se uma versão futura mudar essa API, o programa tenta baixar o post inteiro direto pelo gallery-dl (sem a janela de seleção).
- **Páginas web genéricas:** o programa lê o HTML da página. Sites que carregam imagens só com JavaScript (rolagem infinita, galerias dinâmicas) podem mostrar menos imagens do que você vê no navegador.
- **Direitos autorais e termos de uso:** baixe apenas conteúdo seu, livre ou que você tenha permissão para baixar. Baixar vídeos pode violar os termos de serviço de algumas plataformas.
- Vídeos privados, removidos, com restrição de idade, de membros ou bloqueados por região mostram uma mensagem explicando o motivo.

## 7. Versão site (navegador)

Mesma lógica do programa, com interface web (`server.py` + `web/index.html`):

**Mais fácil:** dê dois cliques em `iniciar_site.bat`. Ele cria o ambiente, instala tudo, inicia o servidor e abre o navegador.

Ou manualmente:

```powershell
pip install -r requirements.txt
python server.py
```

Abra http://127.0.0.1:5000. Os arquivos são baixados no computador que roda o servidor (pasta `downloads`) e o navegador mostra o botão **Salvar**. FFmpeg, Deno, cookies e limitações são os mesmos das seções acima.

Por padrão só aceita acesso da própria máquina. Para outro computador da rede use `set HOST=0.0.0.0`; para publicar na internet, acrescente login, limite de uso e proteção contra SSRF antes (o servidor busca qualquer link que receber).

**Docker / hospedagem:** há um `Dockerfile` pronto (já com FFmpeg e Deno). Atenção: YouTube e Instagram costumam bloquear IPs de servidores na nuvem; na sua própria máquina funciona muito melhor.
