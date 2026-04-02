import time
import sys
import re
import json
import requests
import threading
from datetime import datetime, timedelta
from playwright.sync_api import sync_playwright, TimeoutError as PlaywrightTimeoutError

import os

# ─────────────────────────────────────────────────────────────────────────────
# Logging helper — every line gets a timestamp so the Actions log is readable
# ─────────────────────────────────────────────────────────────────────────────
def log(msg, level="INFO"):
    ts = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    prefix = {
        "INFO":    "ℹ️ ",
        "SUCCESS": "✅",
        "WARN":    "⚠️ ",
        "ERROR":   "❌",
        "DEBUG":   "🔍",
        "WAIT":    "⏳",
        "CLICK":   "🖱️ ",
        "NAV":     "🌐",
        "API":     "📡",
        "BOOK":    "🎯",
    }.get(level, "  ")
    print(f"[{ts}] {prefix} {msg}", flush=True)


def save_debug_screenshot(page, label="debug"):
    try:
        filename = f"/tmp/screenshot_{label}_{int(time.time())}.png"
        page.screenshot(path=filename, full_page=True)
        log(f"Screenshot saved → {filename}", "DEBUG")
    except Exception as e:
        log(f"Could not save screenshot: {e}", "WARN")


def navigate_and_wait(page, url, label="page", sleep=2):
    """
    Navigate to a URL and wait for DOM content to load.
    Uses domcontentloaded (NOT networkidle) because the booking site has
    persistent WebSockets/polling that prevent networkidle from ever firing.
    """
    log(f"Navigating to: {url}", "NAV")
    page.goto(url, timeout=30000, wait_until="domcontentloaded")
    # Give React/JS time to render components after DOM is ready
    time.sleep(sleep)
    log(f"Page '{label}' loaded. URL: {page.url}", "NAV")


def try_click_seat(page, seat_number):
    """Try multiple selector strategies to click a specific seat number."""
    strategies = [
        f"[data-seat='{seat_number}']",
        f"[data-spot='{seat_number}']",
        f"[data-id='{seat_number}']",
        f"button[title*='Spot {seat_number}']",
        f"button[title*='Spot #{seat_number}']",
        f"button[title*='Seat {seat_number}']",
        f"button[title*='seat {seat_number}']",
        f"button[aria-label*='Spot {seat_number}']",
        f"button[aria-label*='Seat {seat_number}']",
        f".seat:has-text('{seat_number}')",
        f".spot:has-text('{seat_number}')",
    ]
    for selector in strategies:
        try:
            locator = page.locator(selector)
            c = locator.count()
            if c > 0:
                log(f"Seat {seat_number} found via selector: '{selector}' ({c} element(s))", "CLICK")
                locator.first.click(timeout=3000)
                return True
            else:
                log(f"Selector '{selector}' → 0 matches", "DEBUG")
        except Exception as ex:
            log(f"Selector '{selector}' threw: {ex}", "DEBUG")
    return False


def find_any_available_seat(page):
    """
    Exhaustive fallback: try every known pattern for 'available' seats,
    then dump all button info for debugging.
    """
    log("Running exhaustive available-seat search...", "DEBUG")

    class_strategies = [
        "button.available", "button.free", "button.open",
        "button.seat-available", ".seat.available", ".spot.available",
        "[class*='available']", "[class*='Available']",
        "[status='available']", "[data-status='available']",
        "[data-state='available']",
    ]
    for selector in class_strategies:
        try:
            locator = page.locator(selector)
            c = locator.count()
            log(f"Trying '{selector}' → {c} match(es)", "DEBUG")
            if c > 0:
                log(f"Found available seat via '{selector}'", "CLICK")
                locator.first.click(timeout=3000)
                return True
        except Exception:
            pass

    attr_strategies = [
        "button[title*='Available']", "button[title*='available']",
        "button[aria-label*='Available']", "button[aria-label*='available']",
    ]
    for selector in attr_strategies:
        try:
            locator = page.locator(selector)
            c = locator.count()
            log(f"Trying '{selector}' → {c} match(es)", "DEBUG")
            if c > 0:
                log(f"Found available seat via '{selector}'", "CLICK")
                locator.first.click(timeout=3000)
                return True
        except Exception:
            pass

    try:
        locator = page.locator("button").filter(has_text=re.compile(r"Available", re.IGNORECASE))
        c = locator.count()
        log(f"Text filter 'Available' → {c} match(es)", "DEBUG")
        if c > 0:
            log("Found seat via text filter", "CLICK")
            locator.first.click(timeout=3000)
            return True
    except Exception:
        pass

    # Last resort: dump ALL buttons so user can inspect the log
    log("ALL STRATEGIES EXHAUSTED — dumping all page buttons for inspection:", "WARN")
    try:
        all_btns = page.locator("button")
        count = all_btns.count()
        log(f"Total <button> elements on page: {count}", "DEBUG")
        for i in range(min(count, 60)):
            try:
                btn      = all_btns.nth(i)
                text     = btn.inner_text(timeout=300).strip().replace("\n", " ")
                title    = btn.get_attribute("title") or ""
                aria     = btn.get_attribute("aria-label") or ""
                cls      = btn.get_attribute("class") or ""
                disabled = btn.get_attribute("disabled")
                status   = btn.get_attribute("data-status") or ""
                log(
                    f"  [btn {i:02}] text='{text[:30]}' | title='{title[:30]}' | "
                    f"aria='{aria[:30]}' | class='{cls[:50]}' | disabled={disabled} | status='{status}'",
                    "DEBUG"
                )
            except Exception:
                pass
    except Exception as e:
        log(f"Could not enumerate buttons: {e}", "WARN")

    return False


def confirm_booking(page):
    """Handle the booking confirmation modal and wait for the result."""
    log("Waiting for confirmation modal to appear...", "INFO")
    time.sleep(1.5)
    save_debug_screenshot(page, "before_confirm")

    # Try to tick the T&C checkbox
    terms_selectors = [
        "button#terms", "input#terms", "[id='terms']",
        "button[role='checkbox']", "input[type='checkbox']",
        "label[for='terms']", "[class*='terms']", "[class*='agree']",
    ]
    terms_clicked = False
    for sel in terms_selectors:
        try:
            el = page.locator(sel)
            c = el.count()
            log(f"Terms selector '{sel}' → {c} match(es)", "DEBUG")
            if c > 0:
                log(f"Clicking T&C element: {sel}", "CLICK")
                el.first.click(force=True, timeout=3000)
                terms_clicked = True
                time.sleep(0.5)
                break
        except Exception as ex:
            log(f"T&C selector '{sel}' threw: {ex}", "DEBUG")

    if not terms_clicked:
        log("Could not find T&C checkbox — attempting confirm anyway", "WARN")

    # Click the Confirm button
    confirm_selectors = [
        "button:has-text('Confirm')", "button:has-text('Book')",
        "button:has-text('Submit')", "button:has-text('Proceed')",
        "button[type='submit']", "[class*='confirm']", "[class*='book-btn']",
    ]
    confirm_clicked = False
    for sel in confirm_selectors:
        try:
            el = page.locator(sel)
            c = el.count()
            log(f"Confirm selector '{sel}' → {c} match(es)", "DEBUG")
            if c > 0:
                log(f"Clicking confirm button: {sel}", "CLICK")
                el.first.click(timeout=5000)
                confirm_clicked = True
                break
        except Exception as ex:
            log(f"Confirm selector '{sel}' threw: {ex}", "DEBUG")

    if not confirm_clicked:
        log("Could not find the Confirm button!", "ERROR")
        save_debug_screenshot(page, "no_confirm_button")
        return False

    # ── Wait for the "Securing Your Spot" modal to fully resolve ──────────
    # The site shows a loading spinner/modal after clicking Confirm.
    # We must NOT close the browser until this resolves into either a
    # success state (URL change / success text) or an error state.
    log("Confirm clicked. Waiting for 'Securing Your Spot' modal to resolve (max 30s)...", "WAIT")

    # Success signals — exact strings from the "Booking Confirmed!" page
    success_texts = [
        "Booking Confirmed!",           # <h1> heading on success page
        "Booking Confirmed",            # without exclamation mark fallback
        "successfully reserved",        # subtitle: "Your spot has been successfully reserved"
        "Successfully Booked",
        "Booking successful",
        "Your Spot is Secured",
        "Spot Secured",
        "Status\nBooked",               # Status field in booking details card
    ]
    # Error/failure signals — be specific to avoid false positive matches
    failure_texts = [
        "Booking Failed",
        "Slot Unavailable",
        "slot is no longer available",
        "Already Booked",
        "could not complete your booking",
    ]

    url_before = page.url
    deadline = time.time() + 30  # wait up to 30 seconds

    while time.time() < deadline:
        time.sleep(0.5)

        current_url = page.url
        # 1a. PRIMARY: success URL pattern — most reliable signal
        #     e.g. /slots/{id}/success?booking_id=xxxxxxxx
        if "/success" in current_url and "booking_id=" in current_url:
            log(f"SUCCESS URL detected → {current_url}", "NAV")
            save_debug_screenshot(page, "after_confirm")
            log("🎉 BOOKING CONFIRMED! Redirected to success page.", "SUCCESS")
            # Extract and log the booking ID for reference
            try:
                booking_id = current_url.split("booking_id=")[-1].split("&")[0]
                log(f"Booking ID: {booking_id}", "SUCCESS")
            except Exception:
                pass
            return True

        # 1b. FALLBACK: any other URL change away from the seats page
        if current_url != url_before:
            log(f"URL changed → {current_url}", "NAV")
            save_debug_screenshot(page, "after_confirm")
            log("BOOKING CONFIRMED! URL changed after confirmation.", "SUCCESS")
            return True

        # 2. Check for success text anywhere on the page
        try:
            body_text = page.locator("body").inner_text(timeout=1000)
            for txt in success_texts:
                if txt.lower() in body_text.lower():
                    log(f"Success text found on page: '{txt}'", "SUCCESS")
                    save_debug_screenshot(page, "after_confirm")
                    log("BOOKING CONFIRMED! Success text detected.", "SUCCESS")
                    return True

            # 3. Check for explicit failure text
            for txt in failure_texts:
                if txt.lower() in body_text.lower():
                    log(f"Failure text found on page: '{txt}' — booking likely FAILED.", "ERROR")
                    save_debug_screenshot(page, "booking_failed")
                    return False
        except Exception:
            pass

        # 4. Check if the "Securing Your Spot" spinner is gone
        try:
            securing_locator = page.locator("text=Securing Your Spot")
            if securing_locator.count() == 0:
                # Spinner gone — take a screenshot and inspect
                log("'Securing Your Spot' modal disappeared. Checking result...", "INFO")
                time.sleep(1)  # let React paint the final state
                save_debug_screenshot(page, "after_confirm")
                # Re-check body text after modal gone
                body_text = page.locator("body").inner_text(timeout=2000)
                for txt in success_texts:
                    if txt.lower() in body_text.lower():
                        log(f"Success text found after modal closed: '{txt}'", "SUCCESS")
                        log("BOOKING CONFIRMED! Slot successfully reserved.", "SUCCESS")
                        return True
                for txt in failure_texts:
                    if txt.lower() in body_text.lower():
                        log(f"Failure text after modal closed: '{txt}'", "ERROR")
                        return False
                # Modal gone but no clear result — log body and assume success if URL changed
                if page.url != url_before:
                    log("URL changed after modal closed. Assuming success.", "SUCCESS")
                    return True
                log("Modal closed but no success/failure text detected. Check screenshot.", "WARN")
                save_debug_screenshot(page, "ambiguous_result")
                return False
        except Exception:
            pass

        remaining = int(deadline - time.time())
        if remaining % 5 == 0 and remaining > 0:
            log(f"Still waiting for booking to resolve... {remaining}s left", "WAIT")

    # Timed out waiting for result
    log("TIMEOUT: 'Securing Your Spot' modal did NOT resolve within 30s.", "ERROR")
    save_debug_screenshot(page, "securing_timeout")
    return False


def main():
    print("=" * 60, flush=True)
    print("  Sports Booking Automation Script", flush=True)
    print(f"  Script started at: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}", flush=True)
    print("=" * 60, flush=True)

    # ── Credentials ──────────────────────────────────────────────
    email    = os.getenv("BOOKING_EMAIL")    or input("Enter your email: ")
    password = os.getenv("BOOKING_PASSWORD") or input("Enter your password: ")

    # ── Target booking time ───────────────────────────────────────
    # IMPORTANT: GitHub Actions runners are in UTC.
    # 5:00 AM IST = 23:30:00 UTC. The env var BOOKING_TIME must be UTC time.
    target_time_input = os.getenv("BOOKING_TIME") or "05:00:00"
    log(f"BOOKING_TIME env = '{target_time_input}' (runner clock: {datetime.now().strftime('%H:%M:%S')})", "INFO")

    # ── Slot definitions ──────────────────────────────────────────
    SLOT_IDS = {
        "1":  {"time": "7:00 AM – 7:45 AM",   "id": "0d7aec08-0168-423a-8d00-3d105bd2036b"},
        "2":  {"time": "8:00 AM – 8:45 AM",   "id": "b10cfcfd-447e-4ce2-86d3-d7e78c6e8961"},
        "3":  {"time": "9:00 AM – 9:45 AM",   "id": "b8af2fe8-6325-4ae5-a0c5-cac98710a19c"},
        "4":  {"time": "10:00 AM – 10:45 AM", "id": "89d0f036-28ff-48a5-a72b-41da8a542657"},
        "5":  {"time": "11:00 AM – 11:45 AM", "id": "dc35d4e1-d598-412a-8589-e2b50b82e25f"},
        "6":  {"time": "12:00 PM – 12:45 PM", "id": "32e329a7-35fd-48c0-b68d-d8b19eb271e1"},
        "7":  {"time": "2:00 PM – 2:45 PM",   "id": "c048afc1-eb3e-42ab-91ee-f7b228486dae"},
        "8":  {"time": "3:00 PM – 3:45 PM",   "id": "6aab4a80-11af-4da7-97c3-57bd6bf9c3de"},
        "9":  {"time": "4:00 PM – 4:45 PM",   "id": "3cc82a3e-b53c-400c-95c8-3a0d23fc4e03"},
        "10": {"time": "5:00 PM – 5:45 PM",   "id": "1abe15bc-ce98-4e4a-bf75-1fcdb6d8b87c"},
        "11": {"time": "6:00 PM – 6:45 PM",   "id": "6fc3acf0-bcf0-4968-bd87-36eeb90f21fa"},
    }

    choice = os.getenv("BOOKING_SLOT")
    log(f"BOOKING_SLOT env = '{choice}'", "INFO")

    if not choice or choice not in SLOT_IDS:
        print("\n=== Available Time Slots ===", flush=True)
        for key, val in SLOT_IDS.items():
            print(f"{key}. {val['time']}", flush=True)
        choice = "-1"
        while choice not in SLOT_IDS:
            choice = input("\nEnter the number of the time slot you want to book: ")

    selected_slot = SLOT_IDS[choice]
    log(f"Selected slot: {selected_slot['time']} (ID: {selected_slot['id']})", "BOOK")

    sport_id  = "fdbbe72e-ea45-4ccb-afc1-dfcab4b49c97"
    seats_url = f"https://sports.mitwpu.edu.in/sports/{sport_id}/slots/{selected_slot['id']}/seats"

    # ── Launch browser ────────────────────────────────────────────
    headless_env = os.getenv("HEADLESS", "1").lower()
    is_headless  = headless_env in ("1", "true", "yes")
    log(f"Launching Chromium (headless={is_headless})...", "INFO")

    with sync_playwright() as p:
        browser = p.chromium.launch(
            headless=is_headless,
            args=["--no-sandbox", "--disable-setuid-sandbox", "--disable-dev-shm-usage"]
        )
        context = browser.new_context(
            viewport={"width": 1280, "height": 900},
            user_agent="Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/121.0.0.0 Safari/537.36"
        )
        page = context.new_page()

        # ── API Interceptor ───────────────────────────────────────
        intercepted_booked_spots = []
        # Event that fires the moment the bookings API responds.
        # We wait on this instead of a blind sleep so we act exactly
        # when the data is ready, not before or wastefully after.
        bookings_api_event = threading.Event()

        def intercept_bookings(response):
            if "/rest/v1/bookings?select=" in response.url and response.request.method == "GET":
                log(f"Bookings API hit: {response.url[:100]}", "API")
                try:
                    data = response.json()
                    if isinstance(data, list):
                        for b in data:
                            seat = b.get("seat_number")
                            if seat is not None:
                                intercepted_booked_spots.append(seat)
                        log(f"API response parsed. Booked seats so far: {intercepted_booked_spots}", "API")
                    else:
                        log(f"Unexpected API response type: {type(data)}", "WARN")
                except Exception as ex:
                    log(f"Could not parse bookings API response: {ex}", "WARN")
                finally:
                    bookings_api_event.set()  # Signal: API responded, real data incoming

        page.on("response", intercept_bookings)

        try:
            # ── Step 1: Login ─────────────────────────────────────
            navigate_and_wait(page, "https://sports.mitwpu.edu.in", "home")
            save_debug_screenshot(page, "login_page")

            log("Filling email...", "CLICK")
            email_selector = "input[type='email'], input[placeholder*='mail' i], input[name*='email' i]"
            page.wait_for_selector(email_selector, timeout=10000)
            page.locator(email_selector).first.fill(email)

            log("Filling password...", "CLICK")
            page.locator("input[type='password']").first.fill(password)

            log("Clicking login button...", "CLICK")
            page.locator("button[type='submit'], button:has-text('Login'), button:has-text('Sign In')").first.click()

            log("Waiting for post-login page load...", "INFO")
            # Use domcontentloaded here too — site has persistent connections
            try:
                page.wait_for_load_state("domcontentloaded", timeout=10000)
            except Exception:
                pass
            time.sleep(2)

            log(f"Post-login URL: {page.url}", "NAV")
            save_debug_screenshot(page, "after_login")

            if "login" in page.url.lower() or "signin" in page.url.lower():
                log("Still on login page — login FAILED! Check BOOKING_EMAIL / BOOKING_PASSWORD secrets.", "ERROR")
                save_debug_screenshot(page, "login_failed")
                return

            log("Login successful!", "SUCCESS")

            # ── Step 2: Wait until target time ───────────────────
            log(f"Runner current time: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')} UTC", "WAIT")
            log(f"Target booking time string: '{target_time_input}'", "WAIT")

            try:
                now = datetime.now()
                target_time = datetime.strptime(target_time_input, "%H:%M:%S").replace(
                    year=now.year, month=now.month, day=now.day
                )

                seconds_past = (now - target_time).total_seconds()

                if seconds_past > 0:
                    if seconds_past <= 2700:
                        # Target passed within the last 45 minutes:
                        # GitHub Actions cron fired late — proceed immediately.
                        log(
                            f"Target time {target_time_input} passed {seconds_past:.0f}s ago "
                            f"(cron fired late). Proceeding immediately!",
                            "WARN"
                        )
                    else:
                        # Truly tomorrow's booking
                        target_time += timedelta(days=1)
                        log(f"Target time is tomorrow: {target_time}", "WAIT")
                        # Wait normally
                        last_log = 0
                        while True:
                            now = datetime.now()
                            if now >= target_time:
                                break
                            secs_left = (target_time - now).total_seconds()
                            if time.time() - last_log >= 30:
                                log(f"Waiting... {secs_left:.0f}s remaining (now={now.strftime('%H:%M:%S')})", "WAIT")
                                last_log = time.time()
                            time.sleep(1 if secs_left > 10 else 0.005)
                else:
                    # Target is in the future — wait for it
                    log(f"Will fire booking at: {target_time.strftime('%Y-%m-%d %H:%M:%S')} UTC", "WAIT")
                    last_log = 0
                    while True:
                        now = datetime.now()
                        if now >= target_time:
                            break
                        secs_left = (target_time - now).total_seconds()
                        if time.time() - last_log >= 30:
                            log(f"Waiting... {secs_left:.0f}s remaining (now={now.strftime('%H:%M:%S')})", "WAIT")
                            last_log = time.time()
                        time.sleep(1 if secs_left > 10 else 0.005)

                log(f"TARGET TIME REACHED! Firing booking NOW at {datetime.now().strftime('%H:%M:%S.%f')}", "BOOK")

            except Exception as e:
                log(f"Could not parse time format: {e}. Proceeding immediately.", "WARN")

            # ── Step 3: Navigate to seats page ───────────────────
            # Use domcontentloaded — site has WebSockets that block networkidle forever.
            log(f"Navigating to seats page: {seats_url}", "NAV")
            page.goto(seats_url, timeout=30000, wait_until="domcontentloaded")
            log("DOM ready. Waiting for bookings API to respond...", "WAIT")

            # Block here until the bookings API call completes (max 12s).
            # This is the moment React gets the real seat data and starts rendering.
            api_responded = bookings_api_event.wait(timeout=12)
            if api_responded:
                log("Bookings API confirmed. Giving React 2.5s to paint seat buttons...", "INFO")
                time.sleep(2.5)   # React re-render time after API response
            else:
                log("Bookings API did NOT respond in 12s — page may be stuck. Sleeping 5s and trying anyway.", "WARN")
                time.sleep(5)

            log(f"Seats page ready. URL: {page.url}", "NAV")
            save_debug_screenshot(page, "seats_page")

            # ── Step 4: Analyse API data ──────────────────────────
            all_spots  = [1, 2, 3, 4]
            free_spots = [s for s in all_spots if s not in set(intercepted_booked_spots)]
            log(f"All spots: {all_spots}", "API")
            log(f"Booked spots (from API): {intercepted_booked_spots}", "API")
            log(f"Free spots (calculated): {free_spots}", "API")

            if not free_spots:
                log("ALL SPOTS ARE BOOKED according to API — nothing to click.", "ERROR")

            # ── Step 5: Print page HTML snippet for debugging ─────
            log("Capturing page HTML for selector debugging...", "DEBUG")
            try:
                body_html = page.inner_html("body")
                log("=== PAGE HTML (first 5000 chars) ===", "DEBUG")
                for line in body_html[:5000].split("\n"):
                    print(f"    {line}", flush=True)
                log("=== END HTML SNIPPET ===", "DEBUG")
            except Exception as e:
                log(f"Could not capture HTML: {e}", "WARN")

            # ── Step 6: Click a seat ──────────────────────────────
            seat_clicked = False

            if free_spots:
                log(f"Attempting API-guided seat selection. Trying spots: {free_spots}", "BOOK")
                for spot_num in free_spots:
                    log(f"Trying spot #{spot_num}...", "BOOK")
                    if try_click_seat(page, spot_num):
                        log(f"Spot #{spot_num} clicked successfully!", "SUCCESS")
                        seat_clicked = True
                        break

            if not seat_clicked:
                log("API-guided approach failed. Running generic fallback...", "WARN")
                seat_clicked = find_any_available_seat(page)

            if not seat_clicked:
                log("FAILED to click any seat. Check screenshots and HTML dump above.", "ERROR")
                save_debug_screenshot(page, "no_seat_clicked")
            else:
                # ── Step 7: Confirm booking ───────────────────────
                log("Seat clicked! Proceeding to confirmation...", "BOOK")
                save_debug_screenshot(page, "seat_clicked")
                booking_ok = confirm_booking(page)
                if booking_ok:
                    log("🎉 BOOKING COMPLETE! Slot successfully reserved. Sweet dreams!", "SUCCESS")
                    save_debug_screenshot(page, "booking_success")
                else:
                    log("Booking confirmation FAILED. Check screenshots.", "ERROR")

        except PlaywrightTimeoutError as e:
            log(f"TIMEOUT ERROR: {e}", "ERROR")
            log("Hint: Website structure may have changed, or an element wasn't visible.", "WARN")
            try:
                save_debug_screenshot(page, "timeout_error")
            except Exception:
                pass
        except Exception as e:
            log(f"UNEXPECTED ERROR: {e}", "ERROR")
            import traceback
            traceback.print_exc()
            try:
                save_debug_screenshot(page, "unexpected_error")
            except Exception:
                pass

        # ── Wrap up ───────────────────────────────────────────────
        log(f"Script finished at {datetime.now().strftime('%Y-%m-%d %H:%M:%S')} UTC", "INFO")

        if not is_headless:
            log("Keeping browser open for local inspection. Press Ctrl+C to exit.", "INFO")
            try:
                while True:
                    time.sleep(1)
            except KeyboardInterrupt:
                log("Closing browser...", "INFO")
        else:
            log("Closing headless browser.", "INFO")

        browser.close()


if __name__ == "__main__":
    main()
