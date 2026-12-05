"""Установщик Moonlight FH для a-Shell. Ставит на этот iPhone последний
релиз Moonlight FH и подписывает его Apple ID игрока, без компьютера.
Урезанный форк siboot (FrizzleM, MIT) на движке BariStore (MIT), часть
логики повторяет SideInstaller by FrizzleM. Подробности в
THIRD_PARTY_NOTICES.md."""

VERSION = "1.0.0"

# Откуда install.sh и `fh update` берут сборку установщика.
REPOSITORY = "simulaxx/moonlight-fh-install"
BRANCH = "main"

# Откуда берётся сам Moonlight FH.
APP_REPOSITORY = "simulaxx/moonlight-ios-fh"
APP_BUNDLE_ID = "foghub.moonlight"
APP_NAME = "Moonlight FH"

COMMAND = "fh"
INSTALL_LINE = "curl -fsSL https://raw.githubusercontent.com/%s/%s/install.sh | sh" % (REPOSITORY, BRANCH)
