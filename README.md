# Twiboost Shop Bot

Отдельный Telegram-бот-магазин для работы с `https://twiboost.com/api/v2`.

## Что умеет

- админ создает лоты внутри бота;
- у лота есть название, описание, фото, `service_id`, минимальное количество и цена за 1 штуку;
- покупатель сам выбирает нужное количество;
- бот считает сумму как `количество * цена за 1`;
- бот создает invoice через Crypto Bot API;
- после оплаты через Crypto Bot заказ создается автоматически;
- все лоты, заказы и платежные заявки хранятся локально в SQLite.

## Подготовка

1. Создайте Telegram-бота через `@BotFather`.
2. В кабинете Twiboost получите API-ключ.
3. Получите токен Crypto Pay API в Crypto Bot.
4. Скопируйте `.env.example` в `.env` и заполните:

```env
BOT_TOKEN=ваш_токен_бота
TWIBOOST_API_KEY=ваш_api_ключ
TWIBOOST_API_URL=https://twiboost.com/api/v2
OWNER_ID=123456789
ALLOWED_USER_IDS=123456789,987654321
DB_PATH=orders.sqlite3
CATALOG_LIMIT=20
CRYPTO_PAY_TOKEN=ваш_токен_crypto_pay
CRYPTO_PAY_BASE_URL=https://pay.crypt.bot/api
CRYPTO_PAY_FIAT=RUB
CRYPTO_PAY_ACCEPTED_ASSETS=
```

Если `CRYPTO_PAY_TOKEN` не заполнен, бот может работать по старому ручному сценарию с картой.

## Установка

```powershell
cd c:\Users\var01\Downloads\автопост\twiboost_order_bot
python -m pip install -r requirements.txt
```

## Запуск

```powershell
python main.py
```

## Команды покупателя

- `/catalog`
- `/lot 1`
- `/buy 1`
- `/myorders`
- `/status 123456`
- `/cancel`

## Команды админа

- `/admin`
- `/addlot`
- `/managelots`
- `/payments`
- `/deletelot 1`
- `/services telegram`
- `/balance`
- `/order 4664 https://t.me/channel/123 1000`
- `/statuses 1,2,3`
- `/refill 123456`
- `/cancelorder 123456`

## Как работает покупка через Crypto Bot

1. Покупатель нажимает `Купить`.
2. Вводит количество.
3. Вводит ссылку.
4. Бот создает invoice через Crypto Bot API.
5. Покупатель оплачивает счет.
6. Бот автоматически проверяет статус invoice.
7. После статуса `paid` бот создает заказ в Twiboost автоматически.

## Источники

- Crypto Pay API: https://help.send.tg/en/articles/10279948-crypto-pay-api
- Twiboost API v2: методы `services`, `add`, `status`, `refill`, `balance`, `cancel`
