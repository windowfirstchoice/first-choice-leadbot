from datetime import date
from leadbot.pricing import quote_windows
from leadbot.area import Visit, next_day_near, split_postcode
from leadbot.compose import Lead, lead_text_for_jack, draft_reply, short_text_for_jack, sms_segments
from leadbot.page import render_page

# Postcodes and streets from Jack's real Monday 4 Jan 2027 schedule (no names).
MON = date(2027, 1, 4)
VISITS = [Visit(MON, pc, st) for pc, st in [
    ("DN16 2RA", "Lunedale Road"), ("DN16 2RD", "Manifold Rd"), ("DN16 2PX", "Eden Dene"),
    ("DN16 2PX", "Eden Dene"), ("DN16 2NG", "Saint John's Road"), ("DN16 2LW", "Annes Crescent"),
    ("DN16 1RA", "Amos Crescent"), ("DN16 1RA", "Amos Crescent"), ("DN16 1RA", "Amos Crescent"),
    ("DN16 1RA", "Amos Crescent"), ("DN16 1RA", "Amos Crescent"), ("DN16 2PJ", "Queensway"),
    ("DN16 1RT", "Franklin Crescent"), ("DN16 1RT", "Franklin Crescent"), ("DN16 1RP", "Newton Road"),
    ("DN16 3GX", "Turnstone Drive"), ("DN16 3UU", "Gadwall Way"), ("DN16 3UU", "Gadwall Way"),
    ("DN16 3WR", "Garganey Walk"), ("DN16 3WR", "Garganey Walk"), ("DN16 3WQ", "Curlew Croft"),
    ("DN16 3WS", "Kingfisher Way"), ("DN16 3WJ", "Whimbrel Chase"), ("DN16 3AF", "Brambling Way"),
    ("DN16 3AF", "Brambling Way"), ("DN16 3EZ", "Osprey Drive"), ("DN16 3FX", "Redshank Drive"),
    ("DN16 2QL", "Staindale Road"),
]]


def test_prices():
    q = quote_windows("semi", 3, conservatory=True)
    assert (q.four_weekly, q.eight_weekly) == (23, 27)
    assert quote_windows("semi", 3).four_weekly == 18
    assert quote_windows("detached", 4, extension=True).eight_weekly == 30
    assert quote_windows("terraced", 3) is None
    assert quote_windows("bungalow", 2) is None


def test_postcode():
    assert split_postcode("dn16 3xy") == ("DN16", "DN16 3")
    assert split_postcode("DN163XY") == ("DN16", "DN16 3")
    assert split_postcode("nonsense") == (None, None)


def test_area():
    m = next_day_near("DN16 3ZZ", VISITS)
    assert m.day == MON and m.match == "sector" and m.jobs_nearby == 12
    m = next_day_near("DN16 9ZZ", VISITS)
    assert m.match == "district"
    assert next_day_near("DN20 8AA", VISITS) is None


def test_text_rules():
    lead = Lead("Sarah", "Facebook ad", "DN16 3ZZ", "3-bed semi with conservatory",
                customer_text="Hi, how much for a 3 bed semi with conservatory?")
    txt = lead_text_for_jack(lead, quote_windows("semi", 3, True), next_day_near(lead.postcode, VISITS))
    assert "buddy" not in txt.lower() and "😊" not in txt
    assert "Monday 4th January" in txt and "£23" in txt
    lead.customer_text = "Hiya 😊"
    assert draft_reply(lead, None, None).endswith("😊")


def test_short_text():
    lead = Lead("Sarah", "Facebook ad", "DN16 3ZZ", "3-bed semi + conservatory")
    q, a = quote_windows("semi", 3, True), next_day_near("DN16 3ZZ", VISITS)
    t = short_text_for_jack(lead, q, a, "https://example.com/l/abc123")
    assert sms_segments(t) <= 2, (t, sms_segments(t))
    assert "Mon 4 Jan" in t and "£23" in t
    page = render_page(lead, q, a)
    assert "Copy reply" in page and "Monday 4th January" in page


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            fn()
    lead = Lead("Sarah", "Facebook ad", "DN16 3ZZ", "3-bed semi with conservatory")
    print(lead_text_for_jack(lead, quote_windows("semi", 3, True), next_day_near(lead.postcode, VISITS)))
    t = short_text_for_jack(lead, quote_windows("semi", 3, True), next_day_near(lead.postcode, VISITS), "https://example.com/l/abc123")
    print("\nSHORT TEXT (%d text%s):\n%s" % (sms_segments(t), "s" if sms_segments(t) > 1 else "", t))
    open("/mnt/project-files/enquiry-bot/sample-lead-page.html", "w").write(render_page(lead, quote_windows("semi", 3, True), next_day_near(lead.postcode, VISITS)))
    print("\nALL TESTS PASSED")


def test_town_matching_ashby():
    from leadbot.app import town_district
    assert town_district("Ashby") == "DN16"
    assert town_district("Ashby, Scunthorpe") == "DN16"
    assert town_district("Kirton") == "DN21"
    assert town_district("Scunthorpe") == "DN15"
    assert town_district("by") == ""


def test_requested_frequency_leads():
    from leadbot.pricing import quote_windows
    q = quote_windows("semi", 3)
    assert q.lines(8)[0].startswith("8 weekly")
    assert q.lines()[0].startswith("4 weekly")
