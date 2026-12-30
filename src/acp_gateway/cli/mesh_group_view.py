"""Show only the public fields of a group decision, never the serialized document."""

import json
import locale
import sys
from datetime import UTC, datetime

from acp_gateway.cli.console import print_line

_ROLES = {
    "worker": "исполнитель",
    "controller": "пульт",
    "relay": "посредник",
    "viewer": "наблюдатель",
    "custodian": "хранитель",
}
_STATES = {
    "identity": "Регистрация для своего диспетчера",
    "proposed": "Приглашение",
    "approved": "Согласие записано. Требуется итоговый документ",
    "declined": "Отказ записан",
    "active": "Состав подтверждён",
    "retired": "Группа отозвана",
    "left": "Вы вышли из группы",
    "expired": "Срок истёк",
    "changed": "Привязка изменилась",
    "preview": "Проверка ролей",
}
_TIMES = {
    "created": ("Issued", "Выдано"),
    "confirm_by": ("Apply before", "Применить до"),
    "until": ("Group expires", "Срок группы до"),
    "valid_until": ("Local deadline", "Местный срок до"),
}


def show(info, language, *, as_json, qr):
    if as_json:
        print_line(json.dumps(info, sort_keys=True))
        return
    ru = (language or locale.getlocale()[0] or "en").lower().startswith("ru")

    def say(en, local):
        return local if ru else en

    def roles(values):
        return ", ".join(_ROLES[v] if ru else v for v in values)

    def pins(device):
        print_line(f"  TLS   {device['tls']}")
        print_line(f"  {say('Key', 'Ключ')}   {device['signing']}")

    state = info["state"]
    heading = say(state, _STATES[state])
    if "group" in info:
        heading += f" · {info['group']} · v{info['revision']}"
    print_line(heading)
    if "computer" in info:
        print_line(f"{info['computer']}  {roles(info.get('roles', ()))}".rstrip())
    if "tls" in info:
        pins(info)
        print_line(
            say(
                "Send this file only to your dispatcher.",
                "Передайте файл только своему диспетчеру.",
            )
        )
    if "issuer" in info:
        print_line(f"{say('Issuer', 'Издатель')}  {info['issuer']}")
    for item in info.get("members", ()):
        print_line(
            f"{item['computer']} · {say('pairing', 'привязка')} {item['generation']} · "
            f"{roles(item['roles'])}"
        )
        pins(item)
    for name, pair in _TIMES.items():
        if name in info:
            dt = datetime.fromtimestamp(info[name], UTC)
            print_line(f"{say(*pair)}  {dt:%Y-%m-%d %H:%M:%S} UTC")
    if "code" in info:
        print_line(f"{say('Code', 'Код')}  {info['code']}")
    if state == "proposed":
        print_line(
            say(
                "Compare the full code independently with the owner. Check each role and deadline.",
                "Сверьте код целиком по независимому каналу владельца. Проверьте роли и сроки.",
            )
        )
    if state == "preview":
        print_line(
            say("Roles match", "Роли совместимы")
            if info["compatible"]
            else say("No confirmed match", "Совместимость не подтверждена")
        )
    if state in ("active", "preview"):
        print_line(
            say(
                "Local membership only. Task and network permissions are unchanged.",
                "Только местная проверка состава. Доступ к сети и задачам не изменился.",
            )
        )
    if qr:
        import segno

        segno.make_qr("ACP-GROUP-V1:" + info["code"].upper()).terminal(out=sys.stdout, compact=True)
