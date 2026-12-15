"""Optional local launcher. Secrets live only in the server process environment."""
import getpass
import os
from pathlib import Path
import warnings
import runpy


def main():
    os.chdir(Path(__file__).resolve().parent)
    print('Escritura Inteligente - configuracao de IA (somente nesta sessao)')
    print('1 - OpenAI | 2 - Gemini | 3 - Ambos | 4 - Sem alterar as chaves atuais')
    choice = input('Opcao: ').strip()
    if choice not in ('1', '2', '3', '4'):
        raise SystemExit('Opcao invalida. Nenhum servidor iniciado.')
    providers = {'1': ('OPENAI_API_KEY',), '2': ('GEMINI_API_KEY',),
                 '3': ('OPENAI_API_KEY', 'GEMINI_API_KEY'), '4': ()}
    for name in providers[choice]:
        with warnings.catch_warnings():
            warnings.simplefilter('error', getpass.GetPassWarning)
            try:
                secret = getpass.getpass(f'{name} (entrada oculta): ').strip()
            except (getpass.GetPassWarning, EOFError, KeyboardInterrupt):
                raise SystemExit('Entrada segura indisponivel ou cancelada. Nenhuma chave gravada.') from None
        if not secret or any(ch.isspace() for ch in secret):
            raise SystemExit('Chave vazia ou invalida. Nenhuma chave gravada.')
        os.environ[name] = secret
        del secret
    print('Servidor iniciando. A presenca da chave nao confirma validade ou saldo.')
    runpy.run_path('run_phase2.py', run_name='__main__')


if __name__ == '__main__':
    main()
