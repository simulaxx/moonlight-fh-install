# Сторонний код и лицензии

## siboot

Установщик сделан из [siboot](https://github.com/FrizzleM/siboot) (папка `ashell`,
коммит 8ef2e212193fe3d20e79e58c0f7a73be93ce2b32 от 4 декабря 2026). siboot
распространяется по MIT, copyright (c) 2026 FrizzleM. Текст MIT лежит в
[LICENSE](LICENSE).

## BariStore

Почти весь движок (папки `mlfh/apple`, `mlfh/device`, `mlfh/pairing`, `mlfh/sign`,
файлы `crypto.py`, `der.py`, `srp.py`, `http.py`, `log.py`, `state.py`, `held.py`,
`ashell.py`, `launcher.py`, папка `certs/` и тесты движка) пришёл в siboot из
[BariStore](https://github.com/barismd/BariStore), ветка `ashell`, версия
1.2.4-alpha.6. Лицензия BariStore:

```
MIT License

Copyright (c) 2026 BariStore contributors

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.
```

## SideInstaller

В установщике есть код и решения из [SideInstaller by FrizzleM](https://github.com/FrizzleM/SideInstaller),
которые siboot перенёс к себе: как приложение подписывается и ставится на iPhone
(`mlfh/install.py`, `mlfh/app.py`), как устроена страница установщика
(`mlfh/web.html`, `mlfh/web.py`). Арт SideInstaller и siboot сюда не попал,
релизы SideInstaller установщик не скачивает и не распространяет. Проект
бесплатный и без рекламы, пожертвований и платных функций.

Полный текст лицензии SideInstaller (взят из `LICENSE.md` в его репозитории):

# SideInstaller License

Copyright (c) 2026 FrizzleM

## 1. Definitions

- **"Software"** means the SideInstaller source code, in whole or in part, including any modifications or derivative works.
- **"Official Releases"** means compiled binaries, IPA files, or other packaged builds of SideInstaller published by the copyright holder (e.g. via GitHub Releases).
- **"Commercial Use"** means any use of the Software or Official Releases that is intended for, or directed toward, commercial advantage or monetary compensation. This includes, but is not limited to: selling the Software or access to it, charging for installation services based on it, bundling it in paid products, or monetizing it through advertising, subscriptions, or donations tied to redistributed copies.

## 2. Grant of Rights

Subject to the conditions below, permission is hereby granted, free of charge, to any person obtaining a copy of the Software to:

- Use, run, and study the Software for personal, educational, and non-commercial purposes;
- Copy and modify the Software;
- Incorporate the Software, in whole or in part, into their own projects;
- Distribute the Software or derivative works **in source code form**, provided this license and the copyright notice above are included and the changes made are clearly indicated.

## 3. Restrictions

The following are **prohibited without prior written authorization** from the copyright holder:

1. **Commercial Use / Monetization.** Any Commercial Use of the Software, of derivative works, or of Official Releases.
2. **Redistribution of Official Releases.** Rehosting, mirroring, repackaging, re-signing, or otherwise redistributing Official Releases (including IPA files), whether modified or unmodified, on any website, app repository, altstore source, file host, or other distribution channel.

Authorization requests may be directed to the copyright holder via the official SideInstaller repository (github.com/FrizzleM). Any authorization granted applies only to the specific use described and may be revoked for non-compliance.

## 4. Attribution

Projects that incorporate the Software must credit "SideInstaller by FrizzleM" and link to the official repository in their documentation or about section.

## 5. Termination

Any violation of this license automatically terminates the rights granted in Section 2. Rights may be reinstated only at the discretion of the copyright holder.

## 6. Disclaimer of Warranty and Liability

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY, FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE COPYRIGHT HOLDER BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM, OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE SOFTWARE.

### Что изменено по сравнению с siboot и SideInstaller

- Установщик ставит одно приложение, Moonlight FH из последнего релиза
  [simulaxx/moonlight-ios-fh](https://github.com/simulaxx/moonlight-ios-fh).
  Каталог, SideStore, LiveContainer, AltStore, Madeira, JIT, вкладка Tools и
  источники приложений удалены.
- Вместо `catalog.py` добавлен `mlfh/release.py`: ищет IPA в последнем релизе
  через GitHub API, при отказе API через страницу релиза, проверяет SHA-256 и
  bundle id `foghub.moonlight`.
- IPA скачивается до того, как установщик просит включить LocalDevVPN. После
  установки он напоминает выключить LocalDevVPN.
- Пакет переименован в `mlfh`, команда в a-Shell называется `fh`, данные лежат в
  `~/Documents/.moonlight-fh`, переменные окружения начинаются с `MLFH_`.
- Имя хоста при сопряжении и имя сертификата заменены на «Moonlight FH».
- Подпись упрощена: App ID с суффиксом команды, как в siboot, без app group,
  без вложенного `ALTCertificate.p12` и без особых entitlements. Increased Memory
  Limit включается, если Apple разрешает.
- Чтение и запись .p12 удалены вместе с импортом сертификатов.
- Страница `mlfh/web.html` написана заново: одна кнопка, шаги с подсказками,
  срок подписи, светлая и тёмная тема.
- Тексты для пользователя переведены на русский. Комментарии в изменённых
  файлах тоже на русском, внутренние docstring движка остались как в оригинале.
- Тесты siboot адаптированы, добавлен `tests/test_mlfh.py`. Rust-оракул из
  `tests/peers/oracle` удалён, ему нужен исходник rootshell, которого здесь нет.

## Иконка Moonlight

`mlfh/assets/icon.png` это `Icon-App-60x60@3x.png` из
[simulaxx/moonlight-ios-fh](https://github.com/simulaxx/moonlight-ios-fh) (коммит
efc0429), форка [moonlight-ios](https://github.com/moonlight-stream/moonlight-ios).
Иконка распространяется по GNU GPL v3, как и Moonlight. Файл не менялся.

## На чём работает

Python 3.13 из a-Shell со стандартной библиотекой и пакет `cryptography`
(Apache-2.0 или BSD-3-Clause), который уже есть в a-Shell. Через pip ничего
не ставится.

Только для тестов: `tests/peers/smolpeer` использует `smoltcp` (0BSD).

## Сертификаты Apple (`mlfh/certs/`)

Apple Root CA, Apple Root CA G3 и промежуточные Apple Worldwide Developer
Relations G2…G6. Это публичные сертификаты Apple, они нужны, чтобы собрать
цепочку подписи и проверять серверы Apple.
