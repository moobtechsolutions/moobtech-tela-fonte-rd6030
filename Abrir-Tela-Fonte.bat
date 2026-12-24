@echo off
rem Abre a tela da fonte RD6030 pro OBS com dois cliques.
rem Deixe este arquivo na mesma pasta do tela-fonte-moobtech.py
rem (ex.: os dois na Area de Trabalho).
cd /d "%~dp0"
start "" pythonw tela-fonte-moobtech.py
