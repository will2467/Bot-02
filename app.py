
import os
import logging
import secrets
from decimal import Decimal

import requests
import psycopg2
from psycopg2.extras import RealDictCursor
from flask import Flask, request, jsonify

# ============================================================
# VORTEX GAMES BOT
# Pagamento manual via Nubank + aprovação pelo administrador.
# ============================================================

app = Flask(__name__)

logging.basicConfig(
    level=os.getenv("LOG_LEVEL", "INFO").upper(),
    format="%(asctime)s %(levelname)s %(name)s: %(message)s",
)
logger = logging.getLogger("vortex")

BOT_TOKEN = os.getenv("BOT_TOKEN", "").strip()
ADMIN_ID = int(os.getenv("ADMIN_ID", "0"))
DATABASE_URL = os.getenv("DATABASE_URL", "").strip()
PAYMENT_URL = os.getenv("PAYMENT_URL", "").strip()
STORAGE_CHANNEL_ID = os.getenv("STORAGE_CHANNEL_ID", "").strip()
PUBLIC_CHANNEL_ID = os.getenv("PUBLIC_CHANNEL_ID", "@GTA5MobileDownloads").strip()
CHANNEL_URL = os.getenv("CHANNEL_URL", "https://t.me/GTA5MobileDownloads").strip()
BOT_USERNAME = os.getenv("BOT_USERNAME", "VortexMobileBR_bot").strip().lstrip("@")
ADMIN_USERNAME = os.getenv("ADMIN_USERNAME", "").strip().lstrip("@")
WEBHOOK_SECRET = os.getenv("WEBHOOK_SECRET", "").strip()

PRICE = Decimal("15.00")
PRODUCT_NAME = "Pacote completo GTA Mobile"

MESSAGE_IDS = [
    ("GTA Mobile Completo", os.getenv("GTA_FULL_MESSAGE_ID", "7")),
    ("GTA Mobile Lite", os.getenv("GTA_LITE_MESSAGE_ID", "8")),
    ("Arquivo extra", os.getenv("EXTRA_FILE_MESSAGE_ID", "9")),
    ("Vídeo de instalação", os.getenv("INSTALL_VIDEO_MESSAGE_ID", "10")),
]

TELEGRAM_API = f"https://api.telegram.org/bot{BOT_TOKEN}" if BOT_TOKEN else ""


# --------------------------- DATABASE ---------------------------

def db_connect():
    if not DATABASE_URL:
        raise RuntimeError("A variável DATABASE_URL não foi configurada.")
    return psycopg2.connect(DATABASE_URL, connect_timeout=15)


def init_database():
    with db_connect() as conn:
        with conn.cursor() as cur:
            cur.execute("""
                CREATE TABLE IF NOT EXISTS orders (
                    id BIGSERIAL PRIMARY KEY,
                    user_id BIGINT NOT NULL,
                    chat_id BIGINT NOT NULL,
                    username TEXT,
                    first_name TEXT,
                    amount NUMERIC(10,2) NOT NULL DEFAULT 15.00,
                    status TEXT NOT NULL DEFAULT 'awaiting_payment',
                    proof_file_id TEXT,
                    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                    approved_at TIMESTAMPTZ
                )
            """)
            cur.execute("""
                CREATE INDEX IF NOT EXISTS orders_user_idx
                ON orders(user_id, created_at DESC)
            """)
            cur.execute("""
                CREATE TABLE IF NOT EXISTS bot_settings (
                    setting_key TEXT PRIMARY KEY,
                    setting_value TEXT NOT NULL
                )
            """)
        conn.commit()
    logger.info("Banco de dados inicializado.")


def create_order(user, chat_id):
    with db_connect() as conn:
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            cur.execute("""
                SELECT id, status FROM orders
                WHERE user_id = %s
                  AND status IN ('awaiting_payment', 'proof_sent', 'under_review')
                ORDER BY created_at DESC
                LIMIT 1
            """, (user["id"],))
            existing = cur.fetchone()
            if existing:
                return existing["id"], existing["status"], False

            cur.execute("""
                INSERT INTO orders
                    (user_id, chat_id, username, first_name, amount, status)
                VALUES (%s, %s, %s, %s, %s, 'awaiting_payment')
                RETURNING id
            """, (
                user["id"], chat_id, user.get("username"),
                user.get("first_name"), PRICE
            ))
            order_id = cur.fetchone()["id"]
        conn.commit()
    return order_id, "awaiting_payment", True


def get_order(order_id):
    with db_connect() as conn:
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            cur.execute("SELECT * FROM orders WHERE id = %s", (order_id,))
            return cur.fetchone()


def update_proof(order_id, file_id):
    with db_connect() as conn:
        with conn.cursor() as cur:
            cur.execute("""
                UPDATE orders
                SET proof_file_id = %s, status = 'proof_sent',
                    updated_at = NOW()
                WHERE id = %s AND status IN ('awaiting_payment', 'proof_sent')
            """, (file_id, order_id))
        conn.commit()


def set_order_status(order_id, status):
    with db_connect() as conn:
        with conn.cursor() as cur:
            if status == "approved":
                cur.execute("""
                    UPDATE orders
                    SET status = %s, approved_at = NOW(), updated_at = NOW()
                    WHERE id = %s AND status <> 'approved'
                """, (status, order_id))
            else:
                cur.execute("""
                    UPDATE orders SET status = %s, updated_at = NOW()
                    WHERE id = %s
                """, (status, order_id))
        conn.commit()


def latest_user_orders(user_id, limit=5):
    with db_connect() as conn:
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            cur.execute("""
                SELECT id, amount, status, created_at
                FROM orders WHERE user_id = %s
                ORDER BY created_at DESC LIMIT %s
            """, (user_id, limit))
            return cur.fetchall()


def save_setting(key, value):
    with db_connect() as conn:
        with conn.cursor() as cur:
            cur.execute("""
                INSERT INTO bot_settings(setting_key, setting_value)
                VALUES (%s, %s)
                ON CONFLICT(setting_key)
                DO UPDATE SET setting_value = EXCLUDED.setting_value
            """, (key, str(value)))
        conn.commit()


def get_setting(key):
    with db_connect() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT setting_value FROM bot_settings WHERE setting_key = %s",
                (key,)
            )
            row = cur.fetchone()
            return row[0] if row else None


# --------------------------- TELEGRAM API ---------------------------

def telegram(method, payload=None):
    if not BOT_TOKEN:
        raise RuntimeError("A variável BOT_TOKEN não foi configurada.")

    response = requests.post(
        f"{TELEGRAM_API}/{method}",
        json=payload or {},
        timeout=35,
    )

    try:
        data = response.json()
    except ValueError:
        raise RuntimeError(
            f"Telegram retornou resposta inválida: HTTP {response.status_code}"
        )

    if not response.ok or not data.get("ok"):
        raise RuntimeError(
            data.get("description", f"Erro Telegram HTTP {response.status_code}")
        )

    return data.get("result")


def send_message(chat_id, text, reply_markup=None):
    payload = {"chat_id": chat_id, "text": text}
    if reply_markup:
        payload["reply_markup"] = reply_markup
    return telegram("sendMessage", payload)


def answer_callback(callback_id, text=""):
    try:
        telegram("answerCallbackQuery", {
            "callback_query_id": callback_id,
            "text": text,
            "show_alert": bool(text),
        })
    except Exception:
        logger.exception("Não foi possível responder ao callback.")


def main_menu():
    return {
        "keyboard": [
            [{"text": "🛒 Comprar pacote"}],
            [{"text": "💳 Consultar pagamento"}, {"text": "📦 Meus downloads"}],
            [{"text": "📢 Nosso canal"}, {"text": "🆘 Atendimento"}],
        ],
        "resize_keyboard": True,
    }


def channel_join_keyboard():
    return {
        "inline_keyboard": [
            [{"text": "📢 ENTRAR NO CANAL", "url": CHANNEL_URL}],
            [{"text": "✅ JÁ ENTREI", "callback_data": "check_membership"}],
        ]
    }


def is_channel_member(user_id):
    try:
        member = telegram("getChatMember", {
            "chat_id": PUBLIC_CHANNEL_ID,
            "user_id": user_id,
        })
        return member.get("status") in (
            "creator", "administrator", "member"
        ) or (
            member.get("status") == "restricted"
            and member.get("is_member", False)
        )
    except Exception:
        logger.exception("Falha ao verificar inscrição no canal.")
        return False


def require_channel(chat_id, user_id):
    if is_channel_member(user_id):
        return True

    send_message(
        chat_id,
        "📢 Para comprar o pacote, primeiro entre no nosso canal. "
        "Depois toque em “JÁ ENTREI”.",
        channel_join_keyboard(),
    )
    return False


# --------------------------- SALES / DELIVERY ---------------------------

def send_purchase_instructions(chat_id, user):
    order_id, status, created = create_order(user, chat_id)

    if status == "proof_sent":
        send_message(
            chat_id,
            f"⏳ Seu pedido #{order_id} já tem comprovante enviado. "
            "Aguarde a conferência do administrador.",
            main_menu(),
        )
        return

    if status == "under_review":
        send_message(
            chat_id,
            f"🔎 Seu pedido #{order_id} está em análise. Aguarde a confirmação.",
            main_menu(),
        )
        return

    if not PAYMENT_URL:
        send_message(
            chat_id,
            "⚠️ O link de pagamento ainda não foi configurado. "
            "Fale com o atendimento."
        )
        return

    text = (
        f"🛒 *{PRODUCT_NAME}*\n\n"
        "Você receberá os 4 itens do pacote:\n"
        "1. GTA Mobile Completo\n"
        "2. GTA Mobile Lite\n"
        "3. Arquivo extra\n"
        "4. Vídeo de instalação\n\n"
        f"💰 *Valor único: R$ {PRICE:.2f}*\n"
        f"📄 Pedido: *#{order_id}*\n\n"
        "1️⃣ Toque no botão abaixo e faça o pagamento pelo Nubank.\n"
        "2️⃣ Depois, envie aqui o comprovante em *foto*.\n"
        "3️⃣ A entrega será feita após a conferência manual."
    )

    markup = {
        "inline_keyboard": [
            [{"text": "💜 PAGAR R$ 15,00 NO NUBANK", "url": PAYMENT_URL}]
        ]
    }

    send_message(chat_id, text, markup)


def send_admin_proof(order, photo_file_id):
    username = f"@{order['username']}" if order.get("username") else "sem username"

    caption = (
        f"🧾 COMPROVANTE RECEBIDO\n\n"
        f"Pedido: #{order['id']}\n"
        f"Cliente: {order.get('first_name') or 'Não informado'}\n"
        f"Usuário: {username}\n"
        f"ID Telegram: {order['user_id']}\n"
        f"Valor: R$ {Decimal(order['amount']):.2f}\n\n"
        "Confira o recebimento no Nubank antes de aprovar."
    )

    markup = {
        "inline_keyboard": [[
            {
                "text": "✅ APROVAR E ENTREGAR",
                "callback_data": f"approve:{order['id']}"
            },
            {
                "text": "❌ REJEITAR",
                "callback_data": f"reject:{order['id']}"
            },
        ]]
    }

    telegram("sendPhoto", {
        "chat_id": ADMIN_ID,
        "photo": photo_file_id,
        "caption": caption,
        "reply_markup": markup,
    })


def deliver_order(order):
    if not STORAGE_CHANNEL_ID:
        raise RuntimeError("STORAGE_CHANNEL_ID não configurado.")

    sent = []

    for label, message_id in MESSAGE_IDS:
        if not message_id or not str(message_id).isdigit():
            raise RuntimeError(f"ID da mensagem inválido para: {label}")

        telegram("copyMessage", {
            "chat_id": order["chat_id"],
            "from_chat_id": STORAGE_CHANNEL_ID,
            "message_id": int(message_id),
        })

        sent.append(label)

    return sent


def approve_order(order_id, admin_chat_id):
    order = get_order(order_id)

    if not order:
        send_message(admin_chat_id, "Pedido não encontrado.")
        return

    if order["status"] == "approved":
        send_message(admin_chat_id, f"Pedido #{order_id} já foi aprovado.")
        return

    if order["status"] not in ("proof_sent", "under_review"):
        send_message(admin_chat_id, "Esse pedido não está aguardando aprovação.")
        return

    try:
        deliver_order(order)
        set_order_status(order_id, "approved")

        send_message(
            order["chat_id"],
            f"✅ Pagamento confirmado! Pedido #{order_id} aprovado.\n\n"
            "Aqui estão os 4 itens do pacote. Guarde os arquivos "
            "e siga o vídeo de instalação.",
            main_menu(),
        )

        send_message(
            admin_chat_id,
            f"✅ Pedido #{order_id} aprovado e os 4 itens foram enviados."
        )

    except Exception:
        logger.exception("Falha na entrega do pedido %s", order_id)
        set_order_status(order_id, "under_review")

        send_message(
            admin_chat_id,
            f"⚠️ Não foi possível concluir a entrega do pedido #{order_id}. "
            "Ele continua em análise. Confira os logs antes de tentar novamente.",
        )


def reject_order(order_id, admin_chat_id):
    order = get_order(order_id)

    if not order:
        send_message(admin_chat_id, "Pedido não encontrado.")
        return

    if order["status"] == "approved":
        send_message(
            admin_chat_id,
            "Esse pedido já foi aprovado e não pode ser rejeitado."
        )
        return

    set_order_status(order_id, "rejected")

    send_message(
        order["chat_id"],
        f"❌ O comprovante do pedido #{order_id} não foi aprovado.\n"
        "Confira os dados do pagamento e fale com o atendimento se precisar.",
        main_menu(),
    )

    send_message(admin_chat_id, f"Pedido #{order_id} rejeitado.")


# --------------------------- CHANNEL WELCOME POST ---------------------------

def publish_welcome():
    text = (
        "🎮 VORTEX GAMES\n\n"
        "Bem-vindo ao canal oficial!\n\n"
        "📦 Pacote GTA Mobile completo\n"
        "Inclui GTA Mobile Completo, GTA Mobile Lite, arquivo extra "
        "e vídeo de instalação.\n\n"
        "💰 Valor único: R$ 15,00\n"
        "🤖 Para comprar, toque no botão abaixo e siga as instruções do bot.\n\n"
        "© VORTEX GAMES. Todos os direitos reservados."
    )

    markup = {
        "inline_keyboard": [[
            {
                "text": "🛒 COMPRAR PACOTE",
                "url": f"https://t.me/{BOT_USERNAME}?start=buy",
            }
        ]]
    }

    old_id = get_setting("welcome_message_id")

    if old_id:
        try:
            telegram("editMessageText", {
                "chat_id": PUBLIC_CHANNEL_ID,
                "message_id": int(old_id),
                "text": text,
                "reply_markup": markup,
            })
            message_id = int(old_id)

        except Exception:
            logger.warning(
                "Não foi possível editar a mensagem anterior; publicando outra."
            )
            result = send_channel_welcome(text, markup)
            message_id = result["message_id"]

    else:
        result = send_channel_welcome(text, markup)
        message_id = result["message_id"]

    # Apenas publica ou atualiza. Não fixa automaticamente.
    save_setting("welcome_message_id", message_id)
    return message_id


def send_channel_welcome(text, markup):
    return telegram("sendMessage", {
        "chat_id": PUBLIC_CHANNEL_ID,
        "text": text,
        "reply_markup": markup,
    })


# --------------------------- UPDATE HANDLERS ---------------------------

def process_callback(callback):
    callback_id = callback.get("id")
    data = callback.get("data", "")
    message = callback.get("message") or {}
    chat_id = (message.get("chat") or {}).get("id")
    user = callback.get("from") or {}
    user_id = user.get("id")

    if data == "check_membership":
        if chat_id and user_id and is_channel_member(user_id):
            answer_callback(callback_id, "Inscrição confirmada!")

            send_message(
                chat_id,
                "✅ Tudo certo! Agora você já pode comprar.",
                main_menu(),
            )

            send_purchase_instructions(chat_id, user)

        else:
            answer_callback(
                callback_id,
                "Ainda não consegui confirmar sua entrada. "
                "Entre no canal e tente novamente."
            )

        return

    if user_id != ADMIN_ID:
        answer_callback(
            callback_id,
            "Ação permitida somente ao administrador."
        )
        return

    if data.startswith("approve:"):
        answer_callback(callback_id, "Conferindo pedido...")

        try:
            approve_order(
                int(data.split(":", 1)[1]),
                chat_id or ADMIN_ID
            )
        except Exception:
            logger.exception("Erro ao aprovar pedido.")
            send_message(
                chat_id or ADMIN_ID,
                "Erro ao aprovar o pedido. Confira os logs."
            )

        return

    if data.startswith("reject:"):
        answer_callback(callback_id, "Rejeitando pedido...")

        try:
            reject_order(
                int(data.split(":", 1)[1]),
                chat_id or ADMIN_ID
            )
        except Exception:
            logger.exception("Erro ao rejeitar pedido.")
            send_message(
                chat_id or ADMIN_ID,
                "Erro ao rejeitar o pedido."
            )

        return

    answer_callback(callback_id)


def process_message(message):
    chat = message.get("chat") or {}
    chat_id = chat.get("id")
    user = message.get("from") or {}
    user_id = user.get("id")
    text = (message.get("text") or "").strip()

    if not chat_id or not user_id:
        return

    # Recebimento de comprovante em foto
    if message.get("photo"):
        photos = message["photo"]
        file_id = photos[-1]["file_id"]

        try:
            with db_connect() as conn:
                with conn.cursor(cursor_factory=RealDictCursor) as cur:
                    cur.execute("""
                        SELECT * FROM orders
                        WHERE user_id = %s
                          AND status = 'awaiting_payment'
                        ORDER BY created_at DESC
                        LIMIT 1
                    """, (user_id,))
                    order = cur.fetchone()

                conn.commit()

            if not order:
                send_message(
                    chat_id,
                    "Não encontrei pedido aguardando comprovante. "
                    "Toque em Comprar pacote para iniciar."
                )
                return

            update_proof(order["id"], file_id)
            order = get_order(order["id"])

            send_admin_proof(order, file_id)

            send_message(
                chat_id,
                f"📨 Comprovante do pedido #{order['id']} recebido!\n"
                "Aguarde a conferência manual do pagamento.",
                main_menu(),
            )

        except Exception:
            logger.exception("Erro ao receber comprovante.")
            send_message(
                chat_id,
                "Não consegui registrar o comprovante agora. "
                "Tente novamente mais tarde."
            )

        return

    # Comando /start
    if text.startswith("/start"):
        parts = text.split(maxsplit=1)
        payload = parts[1].strip() if len(parts) > 1 else ""

        send_message(
            chat_id,
            "🎮 *VORTEX GAMES*\n\n"
            "Bem-vindo! Aqui você pode adquirir o pacote completo "
            "GTA Mobile por R$ 15,00.\n"
             "O pagamento é conferido manualmente antes da entrega.",
            main_menu(),
        )

        if payload == "buy":
            if require_channel(chat_id, user_id):
                send_purchase_instructions(chat_id, user)

        return

    # Comprar pacote
    if text in ("🛒 Comprar pacote", "/comprar"):
        if require_channel(chat_id, user_id):
            send_purchase_instructions(chat_id, user)
        return

    # Consultar pagamento
    if text in ("💳 Consultar pagamento", "/consultar"):
        orders = latest_user_orders(user_id)

        if not orders:
            send_message(
                chat_id,
                "Você ainda não possui pedidos.",
      main_menu(),
            )
            return

        lines = ["💳 *Seus pedidos:*"]

        labels = {
            "awaiting_payment": "Aguardando pagamento/comprovante",
            "proof_sent": "Comprovante recebido",
            "under_review": "Em análise",
            "approved": "Aprovado",
            "rejected": "Comprovante rejeitado",
        }

        for order in orders:
            lines.append(
                f"Pedido #{order['id']} — "
                f"{labels.get(order['status'], order['status'])}"
            )

        send_message(chat_id, "\n".join(lines), main_menu())
        return

    # Meus downloads
    if text in ("📦 Meus downloads", "/downloads"):
        orders = latest_user_orders(user_id)
        approved = [
            order for order in orders
            if order["status"] == "approved"
        ]
if approved:
            send_message(
                chat_id,
                "✅ Você possui pedido aprovado: "
                + ", ".join(f"#{order['id']}" for order in approved)
                + ". Se precisar receber os arquivos novamente, "
                "fale com o atendimento.",
                main_menu(),
            )
        else:
            send_message(
                chat_id,
                "Ainda não há pedidos aprovados na sua conta.",
                main_menu(),
            )

        return

    # Canal
    if text in ("📢 Nosso canal", "/canal"):
        send_message(
            chat_id,
            f"📢 Canal oficial: {CHANNEL_URL}",
            main_menu(),
        )
        return

    # Atendimento
    if text in ("🆘 Atendimento", "/atendimento"):
        contact = (
            f"@{ADMIN_USERNAME}"
            if ADMIN_USERNAME
            else "o administrador"
        )
        return

    # Painel administrativo
    if text == "/admin":
        if user_id == ADMIN_ID:
            send_message(
                chat_id,
                "🔐 Painel administrativo\n\n"
                "/publicar_boas_vindas — publicar ou atualizar "
                "a mensagem do canal.\n"
                "/admin — mostrar este painel.",
            )
        else:
            send_message(chat_id, "Você não tem autorização.")

        return

    # Publicar mensagem no canal, sem fixar
    if text == "/publicar_boas_vindas":
        if user_id != ADMIN_ID:
            send_message(chat_id, "Você não tem autorização.")
            return

        try:
            message_id = publish_welcome()

            send_message(
                chat_id,
                f"✅ Mensagem publicada no canal. ID: {message_id}. "
                "Você pode fixá-la manualmente."
            )

        except Exception:
            logger.exception("Erro ao publicar mensagem de boas-vindas.")

            send_message(
                chat_id,
            "❌ Não consegui publicar a mensagem. "
                "Confira se o bot é administrador do canal e tem "
                "permissão para publicar mensagens."
            )

        return

    if text and text.startswith("/"):
        send_message(chat_id, "Use /start para abrir o menu.")


def process_update(update):
    callback = update.get("callback_query")

    if callback:
        process_callback(callback)
        return

    message = (
        update.get("message")
        or update.get("edited_message")
    )

    if message:
        process_message(message)

# --------------------------- WEBHOOK ---------------------------

def configure_webhook():
    external_url = (
        os.getenv("RENDER_EXTERNAL_URL", "").strip().rstrip("/")
    )

    if not external_url:
        logger.warning(
            "RENDER_EXTERNAL_URL não definida; "
            "webhook não foi configurado automaticamente."
        )
        return

    payload = {
        "url": f"{external_url}/webhook"
    }

    if WEBHOOK_SECRET:
        payload["secret_token"] = WEBHOOK_SECRET

    telegram("setWebhook", payload)
    logger.info("Webhook configurado.")


@app.route("/", methods=["GET"])
def home():
    return "VORTEX GAMES bot online", 200


@app.route("/health", methods=["GET"])
def health():
    return jsonify({"ok": True}), 200


@app.route("/webhook", methods=["POST"])
def webhook():
    if WEBHOOK_SECRET:
        received = request.headers.get(
            "X-Telegram-Bot-Api-Secret-Token",
            ""
            )

        if not secrets.compare_digest(received, WEBHOOK_SECRET):
            return jsonify({
                "ok": False,
                "error": "Unauthorized"
            }), 401

    update = request.get_json(silent=True) or {}

    try:
        process_update(update)
    except Exception:
        logger.exception("Erro ao processar atualização do Telegram.")

    return jsonify({"ok": True}), 200


# --------------------------- STARTUP ---------------------------

try:
    init_database()
    configure_webhook()

except Exception:
    logger.exception(
        "Falha na inicialização. Verifique as variáveis do Render."
    )
    
