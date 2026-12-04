"""Browser smoke test. Install playwright and Chromium for this optional test."""
import argparse
from playwright.sync_api import sync_playwright,expect


def main():
    p=argparse.ArgumentParser()
    p.add_argument("--url",default="http://127.0.0.1:8080")
    a=p.parse_args()
    with sync_playwright() as pw:
        browser=pw.chromium.launch()
        ctx=browser.new_context(viewport={"width":1280,"height":900})
        mobile=browser.new_context(viewport={"width":390,"height":844},is_mobile=True,has_touch=True)
        alice,bob=ctx.new_page(),mobile.new_page()
        errors=[]
        for page in (alice,bob):page.on("pageerror",lambda error:errors.append(str(error)))
        alice.goto(a.url)
        alice.locator("#roomName").fill("Browser smoke")
        alice.locator("#timer").select_option("0")
        alice.locator("#create button[type=submit], #create button.primary").click()
        expect(alice.locator("#title")).to_have_text("Browser smoke")
        invite=alice.locator("#shareURL").input_value()
        assert "/table/" in invite and "token=" not in invite
        alice.locator("#playerName").fill("Alice")
        alice.locator("#join button").click()
        expect(alice.locator("#seatStatus")).to_contain_text("Alice")
        bob.goto(invite)
        bob.locator("#playerName").fill("Bob")
        bob.locator("#join button").click()
        expect(bob.locator("#seatStatus")).to_contain_text("Bob")
        expect(alice.locator("#seats .seat")).to_have_count(2)
        alice.locator("#start").click()
        expect(alice.locator("#seats .me .card")).to_have_count(2)
        expect(bob.locator("#seats .me .card")).to_have_count(2)
        expect(alice.locator("#seats .seat:not(.me) .card.back")).to_have_count(2)
        expect(bob.locator("#seats .seat:not(.me) .card.back")).to_have_count(2)
        # Find whose turn it is rather than assuming dealer order.
        actor=alice if alice.locator('[data-act="fold"]').is_enabled() else bob
        expect(actor.locator('[data-act="fold"]')).to_be_enabled()
        actor.locator("#amount").fill("40")
        expect(actor.locator("#betSlider")).to_have_value("40")
        alice.evaluate("window.savedCard = document.querySelector('#seats .me .card')")
        actor.locator('[data-act="fold"]').click()
        expect(alice.locator("#result")).not_to_be_empty()
        expect(bob.locator("#result")).not_to_be_empty()
        assert alice.evaluate("window.savedCard === document.querySelector('#seats .me .card')"), "card was replaced on turn update"
        bob.reload()
        expect(bob.locator("#seatStatus")).to_contain_text("Bob")
        bob.locator("#theme").click()
        expect(bob.locator("body")).to_have_attribute("data-theme","midnight")
        bob.locator("#back").click()
        expect(bob.locator("#roomCount")).to_contain_text("1")
        bob.locator("#roomSearch").fill("no-such-room")
        expect(bob.locator("#rooms")).to_contain_text("No matching tables")
        bob.locator("#roomSearch").fill("Browser smoke")
        expect(bob.locator("#rooms")).to_contain_text("Browser smoke")
        alice.locator("#back").click()
        alice.locator("#practiceRoom").click()
        alice.locator("#roomName").fill("Bot practice")
        alice.locator("#maxSeats").fill("2")
        alice.locator("#botCount").select_option("1")
        alice.locator("#create button.primary").click()
        expect(alice.locator("#title")).to_have_text("Bot practice")
        alice.locator("#playerName").fill("Human")
        alice.locator("#join button").click()
        expect(alice.locator("#seats .seat")).to_have_count(2)
        expect(alice.locator("#seats")).to_contain_text("Bot")
        alice.locator("#start").click()
        expect(alice.locator('[data-act="fold"]')).to_be_enabled(timeout=12000)
        alice.locator('[data-act="fold"]').click()
        expect(alice.locator("#result")).not_to_be_empty()
        assert not errors,errors
        browser.close()
        print("Browser smoke passed: two players, private cards, mobile betting, invitation, reconnect, lobby filtering.")


if __name__=="__main__":main()
