#!/usr/bin/env python3
import argparse
import sys
import Config
import logging
import requests
import unicodedata

# curl_cffi mimics a real Chrome TLS/HTTP2 fingerprint, which Cloudflare
# checks. Plain `requests` is identified as a bot and gets a 403.
from curl_cffi import requests as cffi_requests

VINTED_ERRORS = (
    requests.exceptions.RequestException,
    cffi_requests.RequestsError,
    ValueError,
)

parser = argparse.ArgumentParser()

parser.add_argument(
    "--log_excluded",
    action="store_true",
    help="Log excluded items and the matching keyword or seller"
)

parser.add_argument(
    "--notification_disabled",
    action="store_true",
    help="Disable Telegram notifications"
)

args = parser.parse_args()

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s.%(msecs)03d %(levelname)s %(message)s",
    handlers=[logging.StreamHandler(sys.stdout)],
    datefmt="%Y-%m-%d %H:%M:%S",
)

logger = logging.getLogger(__name__)

# Timeout configuration for the requests
timeoutconnection = 30

# List to keep track of already notified items
already_notified_items = set()

# No custom User-Agent: curl_cffi sends one that matches its Chrome fingerprint.
# A UA that doesn't match the TLS fingerprint is itself a bot signal.
headers = {
    "Accept": "application/json, text/plain, */*",
    "Accept-Language": "it-IT,it;q=0.9,en-US;q=0.8,en;q=0.7",
}

# Load already notified item IDs to avoid duplicates
def load_already_notified_items():
    try:
        with open("already_notified_items.txt", "r", errors="ignore") as f:
            for line in f:
                item_id = line.strip()
                if item_id:
                    already_notified_items.add(item_id)

    except FileNotFoundError:
        logger.info("No previous already_notified_items.txt found, starting fresh")
    except IOError as e:
        logger.error(e, exc_info=True)
        sys.exit()


# Save a new notified item to prevent repeated alerts
def save_already_notified_item(item_id):
    try:
        with open("already_notified_items.txt", "a") as f:
            f.write(str(item_id) + "\n")
    except IOError as e:
        logger.error(e, exc_info=True)
        sys.exit()


# Send a Telegram message when a new item is found
def send_telegram_message(item_title, item_price, item_url, item_image, favourite_count, seller):
    from html import escape

    safe_title = escape(str(item_title))

    if len(safe_title) > 33:
        safe_title = safe_title[:30] + "…"

    safe_url = escape(str(item_url), quote=True)

    caption_lines = [
        f'🔗 <a href="{safe_url}">{safe_title}</a>',
        f"💰 {item_price}" + (f" · ❤️ {favourite_count}" if favourite_count > 0 else ""),
    ]

    if seller:
        country_iso_code = (seller.get("country_iso_code") or "").upper()

        if len(country_iso_code) == 2:
            country_flag = "".join(
                chr(ord(char) + 127397)
                for char in country_iso_code
            )
        else:
            country_flag = ""

        city = (seller.get("city") or "").strip()

        location = country_flag

        if city:
            location += f" {city}"

        seller_info = (
            f"👤 {seller.get('login', 'N/D')} · "
            f"⭐ {seller.get('positive_feedback_count', 0)}/{seller.get('feedback_count', 0)}\n"
            f"📦 {seller.get('item_count', 0)} for sale · "
            f"{seller.get('total_items_count', 0)} total · "
            f"👥 {seller.get('followers_count', 0)}\n"
            f"{location}"
        )

        caption_lines.append("")
        caption_lines.append(seller_info)

    caption = "\n".join(caption_lines)

    try:
        if item_image:
            url = f"https://api.telegram.org/bot{Config.telegram_bot_token}/sendPhoto"
            params = {
                "chat_id": Config.telegram_chat_id,
                "photo": item_image,
                "caption": caption,
                "parse_mode": "HTML",
            }
        else:
            url = f"https://api.telegram.org/bot{Config.telegram_bot_token}/sendMessage"
            params = {
                "chat_id": Config.telegram_chat_id,
                "text": caption,
                "parse_mode": "HTML",
            }

        response = requests.post(
            url,
            params=params,
            timeout=timeoutconnection
        )

        if response.status_code != 200:
            logger.error(
                f"Telegram notification failed. "
                f"Status code: {response.status_code}, Response: {response.text}"
            )
        else:
            logger.info("Telegram notification sent: %s", item_url)

    except requests.exceptions.RequestException as e:
        logger.error(f"Error sending Telegram message: {e}")


# Normalize text for keyword matching
def normalize(text):
    return "".join(
        c for c in unicodedata.normalize("NFKD", str(text))
        if not unicodedata.combining(c)
    ).lower()


# Load excluded keywords from file
def load_excluded_keywords():
    keywords = set()

    try:
        with open("excluded_keywords.txt", "r", encoding="utf-8", errors="ignore") as f:
            for line in f:
                keyword = line.strip()

                if keyword and not keyword.startswith("#"):
                    keywords.add(normalize(keyword))

        logger.info("Loaded %s excluded keywords", len(keywords))

    except FileNotFoundError:
        logger.info("No excluded_keywords.txt found, no keywords will be excluded")

    except IOError as e:
        logger.error(e, exc_info=True)
        sys.exit()

    return keywords


# Check if an item title or description contains an excluded keyword
def is_excluded(item_id, item_title, item_description, excluded_keywords, log_excluded):
    if not excluded_keywords:
        return False

    text = normalize(f"{item_title} {item_description}")

    for keyword in excluded_keywords:
        if keyword in text:
            if log_excluded:
                logger.info(
                    f"Excluded item [{item_id}] - matching keyword: '{keyword}'"
                )

            return True

    return False


# Normalize seller usernames for blacklist matching
def normalize_seller(username):
    if not username:
        return ""

    return str(username).strip().lstrip("@").casefold()


# Load excluded seller usernames from file
def load_excluded_sellers():
    sellers = set()

    try:
        with open("excluded_sellers.txt", "r", encoding="utf-8", errors="ignore") as f:
            for line in f:
                username = line.strip()

                # Ignore empty lines and comments
                if username and not username.startswith("#"):
                    sellers.add(normalize_seller(username))

        logger.info("Loaded %s excluded sellers", len(sellers))

    except FileNotFoundError:
        logger.info("No excluded_sellers.txt found, no sellers will be excluded")

    except IOError as e:
        logger.error(e, exc_info=True)
        sys.exit()

    return sellers


# Check if the seller username is in the exclusion list
def is_excluded_seller(item_id, seller, excluded_sellers, log_excluded):
    if not excluded_sellers or not seller:
        return False

    username = normalize_seller(seller.get("login"))

    if username and username in excluded_sellers:
        if log_excluded:
            logger.info(
                f"Excluded item [{item_id}] - matching seller: '{seller.get('login')}'"
            )

        return True

    return False


# Retrieve seller details from Vinted
def get_user_details(user_id, session):
    try:
        url = f"{Config.vinted_url}/api/v2/users/{user_id}"

        response = session.get(
            url,
            headers=headers,
            timeout=timeoutconnection,
        )

        response.raise_for_status()

        data = response.json()

        return data.get("user")

    except VINTED_ERRORS as e:
        logger.error(f"Unable to fetch Vinted user {user_id}: {e}")
        return None


def main(log_excluded=False, notification_disabled=False):

    logger.info("")
    logger.info("========================================")
    logger.info("           VINTED SCANNER")
    logger.info("========================================")
    logger.info("")

    vinted_url = Config.vinted_url

    # Load the list of already notified items
    logger.info("Loading the list of already notified items")
    load_already_notified_items()

    # Load excluded keywords
    excluded_keywords = load_excluded_keywords()

    # Load excluded sellers
    excluded_sellers = load_excluded_sellers()

    # Initialize session
    session = cffi_requests.Session(impersonate="chrome")
    headers["Referer"] = vinted_url.rstrip("/") + "/"

    try:
        home_response = session.get(
            vinted_url,
            headers=headers,
            timeout=timeoutconnection
        )
    
        logger.info("Homepage status: %s", home_response.status_code)
        logger.info("Homepage final URL: %s", home_response.url)
        logger.info("Homepage cookies: %s", list(session.cookies.keys()))
        logger.info("Homepage response server: %s",
                    home_response.headers.get("Server"))
    
    except VINTED_ERRORS as e:
        logger.error("Homepage request failed: %s", e)

    # Loop through each search query defined in Config.py
    for params in Config.queries:

        page = 1

        while page <= getattr(Config, "pages", 2):
            params["page"] = page

            # Request items from the Vinted API based on the search parameters
            try:
                url = f"{Config.vinted_api_url}/svc-catalogue/items"

                response = session.get(
                    url,
                    params=params,
                    headers=headers,
                    timeout=timeoutconnection,
                )

                logger.info("HTTP status: %s", response.status_code)
                logger.info("Response content-type: %s", response.headers.get("Content-Type"))
                logger.info("Response server: %s", response.headers.get("Server"))
                
                if response.status_code == 403:
                    # The start of the block page is only CSS; the message is at the end
                    logger.error("cf-ray: %s", response.headers.get("cf-ray"))
                    logger.error("Vinted response body (end): %s", response.text[-1500:])
                    logger.error(
                        "Session cookie names: %s",
                        list(session.cookies.keys())
                    )
                    break

                logger.info("URL triggered: %s", response.url)

                response.raise_for_status()
                data = response.json()

            except VINTED_ERRORS as e:
                logger.error(f"Unable to fetch Vinted page {page}: {e}")
                break

            items = data.get("items") if isinstance(data, dict) else None

            if not isinstance(items, list):
                logger.error(
                    "Vinted response did not contain an items list "
                    f"(status={response.status_code}, keys={list(data) if isinstance(data, dict) else 'N/A'})"
                )
                break

            logger.info("API has returned: %s items", len(items))

            # Process each item returned in the response
            excluded_counters = 0
            excluded_seller_counters = 0
            already_notified_counter = 0
            notified_counter = 0

            for item in items:
                item_id = str(item["id"])
                item_title = item["title"]

                item_box = item.get("item_box") or {}
                item_description = item_box.get("accessibility_label") or ""

                item_url = vinted_url + item["url"]

                item_price_data = item.get("price") or {}
                amount = item_price_data.get("amount")

                item_amount = (
                    f"{float(amount):.2f}".replace(".", ",")
                    if amount is not None
                    else "N/D"
                )

                item_total_price_data = item.get("total_item_price") or {}
                total_amount = item_total_price_data.get("amount")

                item_total_amount = (
                    f"{float(total_amount):.2f}".replace(".", ",")
                    if total_amount is not None
                    else "N/D"
                )

                item_currency = '€'

                item_price = (
                    f"{item_amount} {item_currency} "
                    f"({item_total_amount} {item_currency} w/fee)"
                    if item_amount != "N/D" and item_total_amount != "N/D"
                    else "N/D"
                )

                favourite_count = item.get("favourite_count") or 0

                item_photo = item.get("photo") or {}
                item_image = item_photo.get("full_size_url")

                # Skip items whose title or description match any excluded keyword
                if is_excluded(
                    item_id,
                    item_title,
                    item_description,
                    excluded_keywords,
                    log_excluded
                ):
                    excluded_counters += 1
                    continue

                # Skip already notified items
                if item_id in already_notified_items:
                    already_notified_counter += 1
                    continue

                # Retrieve seller information to check the blacklist
                user = item.get("user") or {}
                user_id = user.get("id")

                seller = get_user_details(user_id, session)

                # Skip items belonging to excluded sellers
                if is_excluded_seller(
                    item_id,
                    seller,
                    excluded_sellers,
                    log_excluded
                ):
                    excluded_seller_counters += 1
                    continue

                if not notification_disabled:
                    notified_counter += 1

                    # Send Telegram notifications if configured
                    if Config.telegram_bot_token and Config.telegram_chat_id:
                        send_telegram_message(
                            item_title,
                            item_price,
                            item_url,
                            item_image,
                            favourite_count,
                            seller
                        )

                # Mark item as notified and save it
                already_notified_items.add(item_id)
                save_already_notified_item(item_id)

            logger.info(f"Items excluded by keyword: {excluded_counters}")
            logger.info(f"Items excluded by seller: {excluded_seller_counters}")
            logger.info(f"Items already notified: {already_notified_counter}")
            logger.info(f"Items notified: {notified_counter}")

            # If fewer than 96 items were returned, this is the last page
            if len(items) < 96:
                break

            page += 1


if __name__ == "__main__":
    main(args.log_excluded, args.notification_disabled)
