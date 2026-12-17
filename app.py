import os
import logging
from decimal import Decimal

import requests
import psycopg2
from psycopg2.extras import RealDictCursor
from flask import Flask, request, jsonify

app = Flask(__name__)

logging.basicConfig(level=logging.INFO)
log = logging.getLogger("vortex")

TOKEN = os.getenv("BOT_TOKEN", "").strip()
ADMIN = int(os.getenv("ADMIN_ID", "0"))
DB = os.getenv("DATABASE_URL", "").strip()
PAYMENT = os.getenv("PAYMENT_URL", "").strip()
STORAGE = os.getenv("STORAGE_CHANNEL_ID", "").strip()

CHANNEL = os.getenv(
    "PUBLIC_CHANNEL_ID",
    "@GTA5MobileDownloads"
).strip()

CHANNEL_URL = os.getenv(
    "CHANNEL_URL",
    "https://t.me/GTA5MobileDownloads"
).strip()

BOT = os.getenv(
    "BOT_USERNAME",
    "VortexMobileBR_bot"
).strip().lstrip("@")

SECRET = os.getenv("WEBHOOK_SECRET", "").strip()

PRICE = Decimal("15.00")

ITEMS = [
    ("GTA Mobile Completo", "GTA_FULL_MESSAGE_ID", "7"),
    ("GTA Mobile Lite", "GTA_LITE_MESSAGE_ID", "8"),
    ("Arquivo extra", "EXTRA_FILE_MESSAGE_ID", "9"),
    ("Vídeo de instalação", "INSTALL_VIDEO_MESSAGE_ID", "10"),
    ("Mensagem com os links das versões", "DOWNLOAD_LINKS_MESSAGE_ID", "11"),
]

API = f"https://api.telegram.org/bot{TOKEN}"


# ==========================================
# BANCO DE DADOS
# ==========================================

def connect():
    if not DB:
        raise RuntimeError("DATABASE_URL não configurado.")

    return psycopg2.connect(
        DB,
        connect_timeout=15
    )


def init_db():
    with connect() as conn:
        with conn.cursor() as cur:

            cur.execute("""
                CREATE TABLE IF NOT EXISTS vortex_orders (
                    id BIGSERIAL PRIMARY KEY,
                    user_id BIGINT NOT NULL,
                    chat_id BIGINT NOT NULL,
                    username TEXT,
                    first_name TEXT,
                    amount NUMERIC(10,2) DEFAULT 15,
                    status TEXT DEFAULT 'awaiting_payment',
                    proof_file_id TEXT,
                    created_at TIMESTAMPTZ DEFAULT NOW(),
                    updated_at TIMESTAMPTZ DEFAULT NOW(),
                    approved_at TIMESTAMPTZ
                )
            """)

            cur.execute("""
                CREATE TABLE IF NOT EXISTS vortex_bot_settings (
                    setting_key TEXT PRIMARY KEY,
                    setting_value TEXT NOT NULL
                )
            """)

        conn.commit()


def create_order(user, chat):

    with connect() as conn:
        with conn.cursor(
            cursor_factory=RealDictCursor
        ) as cur:

            cur.execute("""
                SELECT id,status
                FROM vortex_orders
                WHERE user_id=%s
                AND status IN (
                    'awaiting_payment',
                    'proof_sent',
                    'under_review'
                )
                ORDER BY id DESC
                LIMIT 1
            """, (user["id"],))

            old = cur.fetchone()

            if old:
                return old["id"], old["status"]

            cur.execute("""
                INSERT INTO vortex_orders
                (
                    user_id,
                    chat_id,
                    username,
                    first_name,
                    amount,
                    status
                )
                VALUES (%s,%s,%s,%s,%s,'awaiting_payment')
                RETURNING id
            """, (
                user["id"],
                chat,
                user.get("username"),
                user.get("first_name"),
                PRICE
            ))

            return cur.fetchone()["id"], "awaiting_payment"


def get_order(order_id):

    with connect() as conn:
        with conn.cursor(
            cursor_factory=RealDictCursor
        ) as cur:

            cur.execute(
                "SELECT * FROM vortex_orders WHERE id=%s",
                (order_id,)
            )

            return cur.fetchone()


def set_status(order_id, status):

    with connect() as conn:
        with conn.cursor() as cur:

            cur.execute("""
                UPDATE vortex_orders
                SET status=%s,
                    updated_at=NOW(),
                    approved_at=CASE
                        WHEN %s='approved' THEN NOW()
                        ELSE approved_at
                    END
                WHERE id=%s
            """, (status, status, order_id))

        conn.commit()


def save_setting(key, value):

    with connect() as conn:
        with conn.cursor() as cur:

            cur.execute("""
                INSERT INTO vortex_bot_settings
                VALUES (%s,%s)
                ON CONFLICT(setting_key)
                DO UPDATE SET
                setting_value=EXCLUDED.setting_value
            """, (key, str(value)))

        conn.commit()


def get_setting(key):

    with connect() as conn:
        with conn.cursor() as cur:

            cur.execute("""
                SELECT setting_value
                FROM vortex_bot_settings
                WHERE setting_key=%s
            """, (key,))

            row = cur.fetchone()

            return row[0] if row else None
            # ==========================================
# TELEGRAM
# ==========================================

def tg(method, data=None):

    if not TOKEN:
        raise RuntimeError("BOT_TOKEN não configurado.")

    response = requests.post(
        API + "/" + method,
        json=data or {},
        timeout=35
    )

    try:
        result = response.json()
    except ValueError:
        raise RuntimeError(
            f"Resposta inválida do Telegram: HTTP {response.status_code}"
        )

    if not response.ok or not result.get("ok"):
        raise RuntimeError(
            result.get("description", "Erro na API do Telegram.")
        )

    return result.get("result")


def send(chat, text, buttons=None):

    data = {
        "chat_id": chat,
        "text": text
    }

    if buttons:
        data["reply_markup"] = buttons

    return tg("sendMessage", data)


def menu():

    return {
        "keyboard": [
            [{"text": "🛒 Comprar pacote"}],
            [
                {"text": "💳 Consultar pagamento"},
                {"text": "📦 Meus downloads"}
            ],
            [
                {"text": "📢 Nosso canal"},
                {"text": "🆘 Atendimento"}
            ]
        ],
        "resize_keyboard": True
    }


def membership(user_id):

    try:
        member = tg("getChatMember", {
            "chat_id": CHANNEL,
            "user_id": user_id
        })

        return (
            member["status"] in (
                "creator",
                "administrator",
                "member"
            )
            or (
                member["status"] == "restricted"
                and member.get("is_member", False)
            )
        )

    except Exception:
        log.exception(
            "Erro ao verificar inscrição no canal"
        )
        return False


def buy_buttons():

    return {
        "inline_keyboard": [
            [{
                "text": "📢 ENTRAR NO CANAL",
                "url": CHANNEL_URL
            }],
            [{
                "text": "✅ JÁ ENTREI",
                "callback_data": "membership"
            }]
        ]
    }


# ==========================================
# PUBLICAÇÃO NO CANAL
# ==========================================

def publish_channel(text):

    return tg("sendMessage", {
        "chat_id": CHANNEL,
        "text": text
    })


def welcome():

    text = (
        "🎮 VORTEX GAMES\n\n"
        "Bem-vindo ao canal oficial!\n\n"
        "📦 Pacote GTA Mobile completo\n"
        "Inclui 4 itens exclusivos.\n\n"
        "💰 Valor único: R$ 15,00\n"
        "🤖 Compre pelo nosso bot.\n\n"
        "© VORTEX GAMES. Todos os direitos reservados."
    )

    result = tg("sendMessage", {
        "chat_id": CHANNEL,
        "text": text,
        "reply_markup": {
            "inline_keyboard": [[{
                "text": "🛒 COMPRAR PACOTE",
                "url": f"https://t.me/{BOT}?start=buy"
            }]]
        }
    })

    save_setting(
        "welcome_message_id",
        result["message_id"]
    )

    return result


# ==========================================
# COMPRA
# ==========================================

def purchase(chat, user):

    if not membership(user["id"]):

        send(
            chat,
            "📢 Entre primeiro no nosso canal:",
            buy_buttons()
        )

        return

    order_id, status = create_order(
        user,
        chat
    )

    if status == "proof_sent":

        send(
            chat,
            f"⏳ Comprovante do pedido #{order_id} recebido. Aguarde."
        )

        return

    if status == "under_review":

        send(
            chat,
            f"🔎 Pedido #{order_id} em análise."
        )

        return

    if not PAYMENT:

        send(
            chat,
            "⚠️ Link de pagamento não configurado."
        )

        return

    text = (
        "🎮 VORTEX GAMES\n\n"
        "📦 Pacote completo GTA Mobile:\n"
        "1. GTA Mobile Completo\n"
        "2. GTA Mobile Lite\n"
        "3. Arquivo extra\n"
        "4. Vídeo de instalação\n"
        "5. Mensagem com os links das versões 64 GB, Lite e Super Lite\n\n"
        "💰 VALOR ÚNICO: R$ 15,00\n"
        f"📄 Pedido: #{order_id}\n\n"
        "Pague pelo Nubank e envie o comprovante "
        "em FOTO aqui no bot.\n"
        "A entrega acontece após conferência manual."
    )

    send(
        chat,
        text,
        {
            "inline_keyboard": [[{
                "text": "💜 PAGAR R$ 15,00",
                "url": PAYMENT
            }]]
        }
            )
    # ==========================================
# COMPROVANTE E ENTREGA
# ==========================================

def receive_proof(message):

    user = message["from"]
    chat = message["chat"]["id"]
    photo = message["photo"][-1]["file_id"]

    with connect() as conn:
        with conn.cursor(
            cursor_factory=RealDictCursor
        ) as cur:

            cur.execute("""
                SELECT *
                FROM vortex_orders
                WHERE user_id=%s
                AND status='awaiting_payment'
                ORDER BY id DESC
                LIMIT 1
            """, (user["id"],))

            order = cur.fetchone()

    if not order:

        send(
            chat,
            "Não encontrei pedido aguardando comprovante."
        )

        return

    with connect() as conn:
        with conn.cursor() as cur:

            cur.execute("""
                UPDATE vortex_orders
                SET proof_file_id=%s,
                    status='proof_sent',
                    updated_at=NOW()
                WHERE id=%s
            """, (photo, order["id"]))

        conn.commit()

    name = order.get("first_name") or "Não informado"

    username = (
        "@" + order["username"]
        if order.get("username")
        else "Sem username"
    )

    caption = (
        "🧾 COMPROVANTE RECEBIDO\n\n"
        f"Pedido: #{order['id']}\n"
        f"Cliente: {name}\n"
        f"Usuário: {username}\n"
        f"ID: {order['user_id']}\n"
        "Valor: R$ 15,00\n\n"
        "Confira o recebimento no Nubank antes de aprovar."
    )

    buttons = {
        "inline_keyboard": [[
            {
                "text": "✅ APROVAR E ENTREGAR",
                "callback_data": f"approve:{order['id']}"
            },
            {
                "text": "❌ REJEITAR",
                "callback_data": f"reject:{order['id']}"
            }
        ]]
    }

    tg("sendPhoto", {
        "chat_id": ADMIN,
        "photo": photo,
        "caption": caption,
        "reply_markup": buttons
    })

    send(
        chat,
        f"📨 Comprovante do pedido #{order['id']} recebido. Aguarde.",
        menu()
    )


def deliver(order):

    if not STORAGE:
        raise RuntimeError(
            "STORAGE_CHANNEL_ID não configurado."
        )

    for name, env_name, default in ITEMS:

        message_id = os.getenv(
            env_name,
            default
        ).strip()

        if not message_id.isdigit():
            raise RuntimeError(
                f"ID inválido: {name}"
            )

        tg("copyMessage", {
            "chat_id": order["chat_id"],
            "from_chat_id": STORAGE,
            "message_id": int(message_id)
        })


def approve(order_id, admin_chat):

    order = get_order(order_id)

    if not order:
        send(admin_chat, "Pedido não encontrado.")
        return

    if order["status"] == "approved":
        send(admin_chat, "Pedido já aprovado.")
        return

    if order["status"] != "proof_sent":
        send(
            admin_chat,
            "Pedido não está aguardando aprovação."
        )
        return

    deliver(order)

    set_status(
        order_id,
        "approved"
    )

    send(
        order["chat_id"],
        f"✅ Pagamento confirmado! Pedido #{order_id} aprovado.\n"
        "Os arquivos e os links de download foram enviados.",
        menu()
    )

    send(
        admin_chat,
        f"✅ Pedido #{order_id} entregue com sucesso."
    )


def reject(order_id, admin_chat):

    order = get_order(order_id)

    if not order:
        send(admin_chat, "Pedido não encontrado.")
        return

    if order["status"] == "approved":
        send(
            admin_chat,
            "Pedido já aprovado. Não pode ser rejeitado."
        )
        return

    set_status(
        order_id,
        "rejected"
    )

    send(
        order["chat_id"],
        "❌ Comprovante não aprovado. Fale com o atendimento.",
        menu()
    )

    send(
        admin_chat,
        f"Pedido #{order_id} rejeitado."
    )
    # ==========================================
# MENSAGENS E COMANDOS
# ==========================================

def process_message(message):

    chat = message["chat"]["id"]
    user = message.get("from", {})
    user_id = user.get("id")
    text = (message.get("text") or "").strip()

    if message.get("photo"):
        receive_proof(message)
        return

    if text.startswith("/publicar"):

        if user_id != ADMIN:
            send(
                chat,
                "Acesso permitido somente ao administrador."
            )
            return

        publication = text.partition(" ")[2].strip()

        if not publication:
            send(
                chat,
                "Use: /publicar Sua mensagem aqui"
            )
            return

        try:
            publish_channel(publication)
            send(chat, "✅ Mensagem publicada no canal.")

        except Exception as error:
            log.exception("Erro ao publicar no canal")
            send(chat, f"❌ Erro ao publicar: {error}")

        return

    if text == "/boasvindas":

        if user_id != ADMIN:
            send(chat, "Acesso somente ao administrador.")
            return

        try:
            welcome()
            send(chat, "✅ Mensagem de boas-vindas publicada.")

        except Exception as error:
            log.exception("Erro ao publicar boas-vindas")
            send(chat, f"❌ Erro: {error}")

        return

    if text.startswith("/start"):

        send(
            chat,
            "🎮 VORTEX GAMES\n"
            "Bem-vindo! Pacote completo por R$ 15,00.",
            menu()
        )

        if text.endswith("buy"):
            purchase(chat, user)

        return

    if text in ("🛒 Comprar pacote", "/comprar"):
        purchase(chat, user)
        return

    if text in ("📢 Nosso canal", "/canal"):

        send(
            chat,
            "📢 Acesse nosso canal:",
            {
                "inline_keyboard": [[{
                    "text": "ABRIR CANAL",
                    "url": CHANNEL_URL
                }]]
            }
        )

        return

    if text in ("🆘 Atendimento", "/atendimento"):

        send(
            chat,
            "Entre em contato com o administrador."
        )

        return

    if text in (
        "💳 Consultar pagamento",
        "/consultar",
        "📦 Meus downloads",
        "/downloads"
    ):

        with connect() as conn:
            with conn.cursor(
                cursor_factory=RealDictCursor
            ) as cur:

                cur.execute("""
                    SELECT id,status,created_at
                    FROM vortex_orders
                    WHERE user_id=%s
                    ORDER BY id DESC
                    LIMIT 5
                """, (user_id,))

                orders = cur.fetchall()

        if not orders:

            send(
                chat,
                "Você ainda não possui pedidos.",
                menu()
            )

            return

        labels = {
            "awaiting_payment": "Aguardando pagamento",
            "proof_sent": "Comprovante recebido",
            "under_review": "Em análise",
            "approved": "Aprovado",
            "rejected": "Rejeitado"
        }

        lines = ["📦 SEUS PEDIDOS"]

        for order in orders:

            lines.append(
                f"Pedido #{order['id']}: "
                f"{labels.get(order['status'], order['status'])}"
            )

        send(
            chat,
            "\n".join(lines),
            menu()
        )


# ==========================================
# BOTÕES
# ==========================================

def process_callback(callback):

    data = callback.get("data", "")
    user = callback.get("from", {})
    user_id = user.get("id")

    chat = (
        callback.get("message") or {}
    ).get("chat", {}).get("id")

    callback_id = callback.get("id")

    if data == "membership":

        if membership(user_id):

            tg("answerCallbackQuery", {
                "callback_query_id": callback_id,
                "text": "Inscrição confirmada!"
            })

            send(
                chat,
                "✅ Tudo certo! Agora pode comprar.",
                menu()
            )

            purchase(chat, user)

        else:

            tg("answerCallbackQuery", {
                "callback_query_id": callback_id,
                "text": "Entre no canal primeiro.",
                "show_alert": True
            })

        return

    if user_id != ADMIN:

        tg("answerCallbackQuery", {
            "callback_query_id": callback_id,
            "text": "Acesso somente ao administrador.",
            "show_alert": True
        })

        return

    try:

        action, order_id = data.split(":")

        tg("answerCallbackQuery", {
            "callback_query_id": callback_id,
            "text": "Processando..."
        })

        if action == "approve":
            approve(int(order_id), chat or ADMIN)

        elif action == "reject":
            reject(int(order_id), chat or ADMIN)

    except Exception:

        log.exception("Erro no botão administrativo")

        send(
            chat or ADMIN,
            "❌ Erro ao processar. Confira os logs."
        )


# ==========================================
# SERVIDOR RENDER
# ==========================================

@app.route("/", methods=["GET"])
def home():

    return jsonify({
        "status": "VORTEX GAMES BOT online"
    })


# CORREÇÃO: aceita os dois caminhos do webhook.

@app.route("/webhook", methods=["POST"])
@app.route("/telegram-webhook", methods=["POST"])
def webhook():

    if SECRET and request.headers.get(
        "X-Telegram-Bot-Api-Secret-Token"
    ) != SECRET:

        return jsonify({
            "error": "unauthorized"
        }), 401

    try:

        init_db()

        update = request.get_json(force=True) or {}

        if "message" in update:
            process_message(update["message"])

        elif "callback_query" in update:
            process_callback(update["callback_query"])

        
        return jsonify({
            "ok": True
        })

    except Exception:
        log.exception("Erro no webhook")

        return jsonify({
            "ok": False
        }), 500


if __name__ == "__main__":
    app.run(
        host="0.0.0.0",
        port=int(os.getenv("PORT", "10000"))
    )
    
