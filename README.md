# Tela da Fonte RD6030 — MoobTech Solutions

Versão atual: **1.0.5**. Botão **Liberar saída** (tecla O) liga/desliga a saída da fonte pelo programa, sem pausar a leitura. Antes, 1.0.4:. Botão **Modo OBS** (ao lado do Pausar) esconde a
barra de título e a barra inferior — ficam só as caixas dos números e o
gráfico, para capturar no OBS. Para voltar: tecla **Esc**, **F11** ou duplo
clique. No Modo OBS, arraste a janela segurando em qualquer lugar dela. Melhorias sobem só a última casa (1.0.1, 1.0.2...);
a primeira casa só muda em alteração grande, por decisão do Geovanne.

Tela vertical (tensão em cima, corrente no meio, potência embaixo, igual
ao display da fonte) com gráfico de tensão/corrente ao lado e o IP da
fonte no rodapé, para capturar no OBS durante os vídeos de bancada.
Lê a fonte Riden RD6030 pelo Wi-Fi, sem cabo e sem o programa oficial.

Só usa a biblioteca padrão do Python (tkinter incluso). Nada para instalar
além do Python 3.

## Como funciona

O módulo Wi-Fi original da RD60xx conecta como **cliente TCP** no PC,
porta **8080**, falando Modbus RTU. Este programa escuta nessa porta,
lê os registradores (0–20) e mostra tensão, corrente e potência.

Pré-requisitos:

1. Fonte já configurada no Wi-Fi apontando para o IP do PC
   (o IP do PC precisa ser fixo/reservado, senão a fonte não encontra).
2. Programa oficial da Riden fechado — só um programa pode escutar a
   fonte por vez.
3. Firewall do Windows liberado para o Python, se ele perguntar.

Uso:

```
python tela-fonte-moobtech.py          # uso normal
python tela-fonte-moobtech.py --demo   # dados falsos, só pra ver a tela
```

No Windows, o `Abrir-Tela-Fonte.bat` abre a tela com dois cliques
(deixe os arquivos na mesma pasta). O `Abrir-Tela-Fonte-Demo.bat` abre
em modo demo, com dados falsos, para testar a tela sem a fonte. Depois de abrir, desligue e
ligue a fonte: ela só procura o PC ao ligar.

No OBS: adicione **Captura de Janela** apontando para esta tela.

## O cadeado das teclas (importante)

Quando um programa de PC conversa com a fonte, o firmware **trava as
teclas do painel** — é de propósito, para não haver dois controles ao
mesmo tempo. A fonte não distingue um programa que só lê de um que
controla: leitura também mantém a trava.

Por isso a tela tem o botão **"Pausar leitura p/ mexer na fonte"**
(ou tecla Espaço): clica, a leitura para na hora e as teclas liberam;
clica em **"Voltar a medir"** e a leitura volta. Quem manda na fonte é
sempre a mão no painel — o programa só enxerga.

Detalhes do comportamento observados na RD6030:

- Escrever 0 no registrador 15 (trava do teclado) destrava, mas a
  leitura seguinte trava de novo. A tela destrava após cada leitura.
- Com a saída desligada o ciclo é lento (janela longa para ajustar);
  com a saída ligada, rápido (tela viva).

## Registradores usados

Mapa público da linha RD60xx (Baldanos/rd6006): modelo 0, temperatura
4–5, V/I de ajuste 8–9, V/I mostrados 10–11, potência 12–13 (32 bits),
tensão de entrada 14, trava do teclado 15, proteção 16, CV/CC 17,
saída 18. Escalas da RD6030: tensão/corrente/potência ÷ 100.
