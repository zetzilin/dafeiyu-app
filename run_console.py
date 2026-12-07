"""Console launcher (used until the desktop app is ready). Python 3.11+, standard library only.

First run: choose a language, enter keys (optionally saved to Windows Credential Manager), pick a model.
Later runs start straight away. Ctrl+C stops.
"""
import getpass
import sys

from engine import config, core, instance, secrets


def ask_keys():
    labels = {'telegram': 'Telegram Bot Token', 'deepseek': 'DeepSeek API Key',
              'tavily': 'Tavily API Key (Enter to skip web search)'}
    typed = {}
    for name in secrets.NAMES:
        if secrets.load(name):
            continue
        value = getpass.getpass(labels[name] + ': ').strip()
        if value:
            typed[name] = value
            secrets.remember_for_this_run(name, value)
    if typed and secrets.available():
        if input('Save these keys to Windows Credential Manager for next time? [y/N]: ').strip().lower() == 'y':
            for name, value in typed.items():
                secrets.set(name, value)
            print('Saved. Only your Windows account can read them.')


def main():
    first = not config.settings_path().exists()
    config.load()
    if not instance.acquire():
        raise core.ApiError('Dafeiyu is already running (desktop app or another console). Close it first.')
    print('Dafeiyu console. Data folder:', config.data_dir())
    if first:
        choice = input('Language / 语言  [1] 中文  [2] English  (default 1): ').strip()
        config.S['language'] = 'en' if choice == '2' else 'zh'
        config.save()
    if '--forget-keys' in sys.argv:
        for name in secrets.NAMES:
            secrets.delete(name)
        print('Saved keys removed.')
    ask_keys()
    if not config.S['model']:
        names = core.check_deepseek(secrets.load('deepseek'))
        default = core.default_model(names)
        print('Available models:', ', '.join(names))
        model = input('Model [' + default + ']: ').strip() or default
        if model not in names:
            raise core.ApiError('Choose a model from the list')
        config.S['model'] = model
        config.save()
    engine = core.Engine(log=print)
    try:
        engine.run()
    except KeyboardInterrupt:
        engine.stop()
        print('Stopped.')


if __name__ == '__main__':
    try:
        main()
    except core.ApiError as exc:
        print('Error:', exc)
        sys.exit(1)
