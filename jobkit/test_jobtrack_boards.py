from __future__ import annotations

import json
import os
import tempfile
import unittest
from unittest import mock

import jobtrack_boards as b
import jobtrack_watch as w
import jobtrack_boards
import jobtrack_watch


FIXTURES = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fixtures")


def fixture(name: str) -> str:
    with open(os.path.join(FIXTURES, name), encoding="utf-8") as handle:
        return handle.read()


def next_page(page_props: dict) -> str:
    return '<html><script id="__NEXT_DATA__" type="application/json">{}</script></html>'.format(
        json.dumps({"props": {"pageProps": page_props}})
    )


class TestRegistry(unittest.TestCase):
    def test_every_board_vendor_is_a_watch_vendor_with_a_fetcher(self):
        for vendor in b.VENDORS:
            self.assertIn(vendor, w.VENDORS)
            self.assertIn(vendor, w.ADAPTERS)
            self.assertIn(vendor, b.FETCHERS)

    def test_fetch_postings_dispatches_to_the_board_fetcher(self):
        posting = w.Posting("1", "T", "u", "", None)
        with mock.patch.dict(b.FETCHERS, {"join": lambda source, timeout: [posting]}):
            self.assertEqual(w.fetch_postings(w.Source("join", "acme")), [posting])


class TestBlockedSites(unittest.TestCase):
    def test_linkedin_and_revolut_are_refused_with_the_reason(self):
        for url, words in (
            ("https://www.linkedin.com/jobs/view/4478783662", "LinkedIn"),
            ("https://www.revolut.com/careers/position/x/", "Revolut"),
        ):
            with self.assertRaises(w.ResolveError) as caught:
                w.resolve_url(url, fetch=False)
            self.assertIn(words, str(caught.exception))
            board, note = w._unwatchable_reason(str(caught.exception))
            self.assertTrue(note.startswith("Posted on "))
            result = w.FollowResult("X", w.UNSUPPORTED, detail=str(caught.exception))
            self.assertFalse(result.needs_connector)


class TestOracle(unittest.TestCase):
    SLUG = "iamjgs.fa.ocs.oraclecloud.com/CX_2"
    PAYLOAD = {"items": [{"TotalJobsCount": 2, "requisitionList": [
        {"Id": "10449", "Title": "Strategy Lead", "PostedDate": "2026-10-12",
         "PrimaryLocation": "Lisbon, Portugal", "WorkplaceType": "Remote",
         "secondaryLocations": [{"Name": "Porto, Portugal"}]},
        {"Id": None, "Title": "No id"},
    ]}]}

    def test_parses_requisitions(self):
        postings, total = b.parse_oracle(self.PAYLOAD, self.SLUG)
        self.assertEqual(total, 2)
        self.assertEqual(len(postings), 1)
        self.assertEqual(postings[0].location, "Lisbon, Portugal; Porto, Portugal; Remote")
        self.assertEqual(
            postings[0].url,
            "https://iamjgs.fa.ocs.oraclecloud.com/hcmUI/CandidateExperience/en/sites/CX_2/job/10449",
        )

    def test_an_empty_search_is_no_postings(self):
        self.assertEqual(b.parse_oracle({"items": []}, self.SLUG), ([], 0))

    def test_resolves_a_job_link(self):
        source = w.resolve_url(
            "https://iamjgs.fa.ocs.oraclecloud.com/hcmUI/CandidateExperience/en/sites/CX_2/job/10449",
            fetch=False,
        )
        self.assertEqual(str(source), "oracle:" + self.SLUG)


class TestCornerstone(unittest.TestCase):
    SLUG = "mytalent.csod.com/1"
    PAYLOAD = {"data": {"totalCount": 1, "requisitions": [
        {"requisitionId": 3863, "displayJobTitle": "AI/ML Engineer",
         "postingEffectiveDate": "10/12/2026", "locations": [{"city": "Porto", "country": "PT"}]},
    ]}}

    def test_parses_requisitions_and_reads_dates_in_the_site_culture(self):
        postings, total = b.parse_cornerstone(self.PAYLOAD, self.SLUG, "pt-PT")
        self.assertEqual(total, 1)
        self.assertEqual(postings[0].posted, "2026-12-10")
        self.assertEqual(postings[0].location, "Porto, PT")
        self.assertEqual(
            postings[0].url,
            "https://mytalent.csod.com/ux/ats/careersite/1/home/requisition/3863?c=mytalent",
        )
        us, _ = b.parse_cornerstone(self.PAYLOAD, self.SLUG, "en-US")
        self.assertEqual(us[0].posted, "2026-10-12")

    def test_reads_the_guest_session_from_the_career_site_page(self):
        page = '{"token":"abc.def","cloud":"https://uk.api.csod.com/","cultureID":16,"cultureName":"pt-PT"}'
        self.assertEqual(b._cornerstone_session(page), ("abc.def", "https://uk.api.csod.com/", 16, "pt-PT"))

    def test_a_page_without_a_token_is_an_adapter_error(self):
        with self.assertRaises(w.AdapterError):
            b._cornerstone_session("<html>maintenance</html>")

    def test_resolves_a_requisition_link(self):
        source = w.resolve_url(
            "https://mytalent.csod.com/ux/ats/careersite/1/home/requisition/3686?c=mytalent", fetch=False
        )
        self.assertEqual(str(source), "cornerstone:" + self.SLUG)


class TestJoin(unittest.TestCase):
    STATE = {"initialState": {"jobs": {"pagination": {"pageCount": 1}, "items": [
        {"id": 16522181, "idParam": "16792192-chief-of-staff-m-f-d", "title": "CHIEF OF STAFF (M/F/D)",
         "createdAt": "2026-07-31T15:49:17.111Z", "workplaceType": "REMOTE",
         "city": {"cityName": "Lisbon", "countryName": "Portugal"}},
    ]}}}

    def test_parses_jobs_from_page_data(self):
        postings, pages = b.parse_join({"props": {"pageProps": self.STATE}}, "poseidon-commscom")
        self.assertEqual(pages, 1)
        self.assertEqual(postings[0].title, "CHIEF OF STAFF (M/F/D)")
        self.assertEqual(postings[0].location, "Lisbon, Portugal; Remote")
        self.assertEqual(postings[0].posted, "2026-07-31")
        self.assertEqual(
            postings[0].url, "https://join.com/companies/poseidon-commscom/16792192-chief-of-staff-m-f-d"
        )

    def test_parses_the_live_page_data_layout(self):
        # join.com moved the jobs from initialState to pageData in Nov 2026.
        with mock.patch.object(b, "_request", return_value=fixture("join_company.html")) as get:
            postings = b.fetch_join(w.Source("join", "poseidon-commscom"), 5)
        self.assertEqual(get.call_count, 1)
        self.assertEqual([p.id for p in postings], ["16522181"])
        self.assertEqual(postings[0].title, "CHIEF OF STAFF (M/F/D)")
        self.assertEqual(postings[0].location, "Lisbon, Portugal; Remote")
        self.assertEqual(
            postings[0].url, "https://join.com/companies/poseidon-commscom/16906949-chief-of-staff-m-f-d"
        )

    def test_page_data_without_a_jobs_list_is_an_adapter_error(self):
        with self.assertRaises(w.AdapterError):
            b.parse_join({"props": {"pageProps": {"pageData": {"mediaItems": {}}}}}, "poseidon-commscom")

    def test_fetch_stops_after_the_last_page(self):
        with mock.patch.object(b, "_request", return_value=next_page(self.STATE)) as get:
            postings = b.fetch_join(w.Source("join", "poseidon-commscom"), 5)
        self.assertEqual(len(postings), 1)
        self.assertEqual(get.call_count, 1)

    def test_resolves_a_job_link(self):
        source = w.resolve_url(
            "https://join.com/companies/poseidon-commscom/16685972-chief-of-staff-m-f-d?pid=e652", fetch=False
        )
        self.assertEqual(str(source), "join:poseidon-commscom")


AVATURE_PAGE = """
<article><h3><a class="article__header__focusable"
  href="https://jobs.siemens-energy.com/en_US/jobs/FolderDetail/Strategy-Manager/304648">
  Strategy Manager (f/m/d)
</a><span class="hot-job-tag">Hot Job</span></h3>
<a class="button" href="https://jobs.siemens-energy.com/en_US/jobs/Login?folderId=304648">Apply</a></article>
<article><h3><a href="https://jobs.siemens-energy.com/en_US/jobs/FolderDetail/Elektroingeni-r/298018">Elektroingeni&oslash;r</a></h3></article>
"""


class TestAvature(unittest.TestCase):
    SLUG = "jobs.siemens-energy.com/en_US/jobs"

    def test_parses_roles_from_the_job_list(self):
        postings = b.parse_avature(AVATURE_PAGE, self.SLUG)
        self.assertEqual([p.id for p in postings], ["304648", "298018"])
        self.assertEqual(postings[0].title, "Strategy Manager (f/m/d)")
        self.assertEqual(postings[1].title, "Elektroingeniør")
        self.assertEqual(
            postings[0].url, "https://jobs.siemens-energy.com/en_US/jobs/FolderDetail/Strategy-Manager/304648"
        )
        self.assertEqual(postings[0].location, "")

    def test_fetch_pages_until_a_page_adds_nothing_new(self):
        pages = [AVATURE_PAGE, AVATURE_PAGE, ""]
        with mock.patch.object(b, "_request", side_effect=pages) as get:
            postings = b.fetch_avature(w.Source("avature", self.SLUG), 5, sleep=lambda s: None)
        self.assertEqual(len(postings), 2)
        self.assertEqual(get.call_count, 2)
        self.assertIn("folderOffset=20", get.call_args_list[1][0][0])

    def test_resolves_a_portal_page_by_its_fingerprint(self):
        source = w._resolve_from_html(
            '<link href="/portal/avature.css">',
            "https://jobs.siemens-energy.com/en_US/Jobs/FolderDetail?folderId=297038",
        )
        self.assertEqual(str(source), "avature:" + self.SLUG)

    def test_fetch_passes_the_board_filter_on_every_page(self):
        pages = [AVATURE_PAGE, ""]
        source = w.Source("avature", self.SLUG + "/29454=964546")
        with mock.patch.object(b, "_request", side_effect=pages) as get:
            postings = b.fetch_avature(source, 5, sleep=lambda s: None)
        self.assertEqual(len(postings), 2)
        urls = [call[0][0] for call in get.call_args_list]
        self.assertEqual(urls[0], "https://jobs.siemens-energy.com/en_US/jobs/Jobs?29454=964546&folderOffset=0")
        self.assertEqual(urls[1], "https://jobs.siemens-energy.com/en_US/jobs/Jobs?29454=964546&folderOffset=20")

    def test_parses_with_a_filtered_slug(self):
        postings = b.parse_avature(AVATURE_PAGE, self.SLUG + "/29454=964546")
        self.assertEqual(postings[0].url,
                         "https://jobs.siemens-energy.com/en_US/jobs/FolderDetail/Strategy-Manager/304648")

    def test_resolve_keeps_the_search_filter_from_the_url(self):
        source = w._resolve_from_html(
            '<link href="/portal/avature.css">',
            "https://jobs.siemens-energy.com/en_US/jobs/Jobs?29454=964546&folderOffset=20",
        )
        self.assertEqual(str(source), "avature:" + self.SLUG + "/29454=964546")

    def test_resolve_keeps_the_list_filter_mode_with_a_filter(self):
        source = w._resolve_from_html(
            '<link href="/portal/avature.css">',
            "https://jobs.siemens-energy.com/en_US/jobs/Jobs/?29454=964546&29454_format=11381"
            "&listFilterMode=1&folderRecordsPerPage=20&",
        )
        self.assertEqual(str(source), "avature:" + self.SLUG + "/29454=964546&listFilterMode=1")

    def test_resolve_ignores_the_list_filter_mode_on_its_own(self):
        source = w._resolve_from_html(
            '<link href="/portal/avature.css">',
            "https://jobs.siemens-energy.com/en_US/jobs/Jobs?listFilterMode=1",
        )
        self.assertEqual(str(source), "avature:" + self.SLUG)

    def test_rejects_a_malformed_slug(self):
        with self.assertRaises(b.AdapterError):
            b.parse_avature("", "jobs.siemens-energy.com/en_US")


class TestEightfold(unittest.TestCase):
    SLUG = "jobs.vodafone.com/vodafone.com"
    PAYLOAD = {"status": 200, "data": {"count": 3, "positions": [
        {"id": 563018697251530, "name": "SME AI", "locations": ["LISBOA, Portugal"],
         "postedTs": 1792368000, "workLocationOption": "hybrid",
         "positionUrl": "/careers/job/563018697251530"},
        {"id": 563018697825563, "name": "Voice Core Support North Manager",
         "locations": ["portugal", "Bucuresti, Romania"], "postedTs": None,
         "workLocationOption": "remote_local"},
        {"id": None, "name": "No id"},
    ]}}

    def test_parses_positions(self):
        postings, total = b.parse_eightfold(self.PAYLOAD, self.SLUG)
        self.assertEqual(total, 3)
        self.assertEqual([p.id for p in postings], ["563018697251530", "563018697825563"])
        self.assertEqual(postings[0].url, "https://jobs.vodafone.com/careers/job/563018697251530")
        self.assertEqual(postings[0].location, "LISBOA, Portugal")
        self.assertEqual(postings[0].posted, "2026-10-19")
        self.assertEqual(postings[1].url, "https://jobs.vodafone.com/careers/job/563018697825563")
        self.assertEqual(postings[1].location, "portugal; Bucuresti, Romania; Remote")
        self.assertIsNone(postings[1].posted)

    def test_fetch_pages_by_offset_and_passes_the_location(self):
        first = {"data": {"count": 3, "positions": self.PAYLOAD["data"]["positions"][:2]}}
        second = {"data": {"count": 3, "positions": [{"id": 7, "name": "Strategy Lead"}]}}
        with mock.patch.object(b, "_request", side_effect=[json.dumps(first), json.dumps(second)]) as get:
            postings = b.fetch_eightfold(w.Source("eightfold", self.SLUG + "/Portugal"), 5)
        self.assertEqual([p.id for p in postings], ["563018697251530", "563018697825563", "7"])
        self.assertIn("domain=vodafone.com", get.call_args_list[0][0][0])
        self.assertIn("location=Portugal", get.call_args_list[0][0][0])
        self.assertIn("start=2", get.call_args_list[1][0][0])

    def test_fetch_stops_when_a_page_adds_nothing_new(self):
        page = json.dumps({"data": {"count": 99, "positions": [{"id": 1, "name": "A"}]}})
        with mock.patch.object(b, "_request", side_effect=[page, page]) as get:
            postings = b.fetch_eightfold(w.Source("eightfold", self.SLUG), 5)
        self.assertEqual(len(postings), 1)
        self.assertEqual(get.call_count, 2)

    def test_resolves_a_job_link_by_its_domain_parameter(self):
        source = w._resolve_from_html(
            '<link href="https://static.vscdn.net/eightfold-font-base.css">',
            "https://jobs.vodafone.com/careers/job/563018697251530?domain=vodafone.com",
        )
        self.assertEqual(str(source), "eightfold:" + self.SLUG)

    def test_resolves_a_job_link_by_the_domain_in_the_page(self):
        source = w._resolve_from_html(
            '<div data-nosnippet>{&#34;domain&#34;: &#34;vodafone.com&#34;}</div> eightfold.ai',
            "https://jobs.vodafone.com/careers/job/563018697251530",
        )
        self.assertEqual(str(source), "eightfold:" + self.SLUG)

    def test_a_page_without_a_domain_is_still_named_unsupported(self):
        with self.assertRaises(w.ResolveError) as caught:
            w._resolve_from_html("powered by eightfold", "https://jobs.example.com/careers")
        self.assertIn("Eightfold", str(caught.exception))


class TestBendingSpoons(unittest.TestCase):
    PROPS = {"list": [
        {"id": "63c548b3521886004f3daec0", "jobTitle": "Product manager", "status": "active",
         "availableAsRemoteInDefaultCountries": True,
         "officeLocations": [{"title": "Milan (Italy)"}, {"title": "London (UK)"}]},
        {"id": "x", "jobTitle": "Closed", "status": "closed", "officeLocations": []},
    ]}

    def test_parses_active_roles(self):
        postings = b.parse_bendingspoons({"props": {"pageProps": self.PROPS}}, "jobs.bendingspoons.com")
        self.assertEqual(len(postings), 1)
        self.assertEqual(postings[0].location, "Milan (Italy); London (UK); Remote")
        self.assertEqual(postings[0].url, "https://jobs.bendingspoons.com/positions/63c548b3521886004f3daec0")

    def test_a_page_without_page_data_is_an_adapter_error(self):
        with mock.patch.object(b, "_request", return_value="<html></html>"):
            with self.assertRaises(w.AdapterError):
                b.fetch_bendingspoons(w.Source("bendingspoons", "jobs.bendingspoons.com"), 5)

    def test_resolves_a_position_link(self):
        source = w.resolve_url("https://jobs.bendingspoons.com/positions/6a7f2b30fbcf071796ff2923", fetch=False)
        self.assertEqual(str(source), "bendingspoons:jobs.bendingspoons.com")


class TestMantu(unittest.TestCase):
    PAGE = json.loads(fixture("mantu_results_page1.json"))

    def test_parses_the_result_cards(self):
        postings, pages = b.parse_mantu(self.PAGE, "mantu")
        self.assertEqual(pages, 2)
        first = postings[0]
        self.assertEqual(first.id, "45049")
        self.assertEqual(first.title, "Tax Intern - French speaker / Internship [F/M/X]")
        self.assertEqual(first.location, "Porto, Portugal")
        self.assertEqual(first.posted, "2026-11-18")
        self.assertEqual(
            first.url, "https://careers.mantu.com/brands/mantu/jobs/tax-intern-french-speaker-internship-f-m-x-45049"
        )
        self.assertEqual(len(postings), 2)

    def test_skips_cards_of_another_brand(self):
        postings, _ = b.parse_mantu(self.PAGE, "mantu")
        page = json.loads(json.dumps(self.PAGE).replace("job_brand&quot;&#x3A;&quot;mantu", "job_brand&quot;&#x3A;&quot;amaris", 1))
        self.assertEqual([p.id for p in b.parse_mantu(page, "mantu")[0]], [p.id for p in postings][1:])

    def test_an_unknown_brand_is_an_adapter_error(self):
        with self.assertRaises(w.AdapterError) as caught:
            b.parse_mantu(self.PAGE, "amaris-consulting")
        self.assertIn("amaris", str(caught.exception))

    def test_a_response_without_results_is_an_adapter_error(self):
        with self.assertRaises(w.AdapterError):
            b.parse_mantu({"total": 0}, "mantu")

    def test_fetch_pages_through_the_brand_filter(self):
        last = dict(self.PAGE, page=2)
        last["html"] = dict(self.PAGE["html"], results=self.PAGE["html"]["results"].replace("45049", "45050"))
        with mock.patch.object(b, "_request", side_effect=[json.dumps(self.PAGE), json.dumps(last)]) as get:
            postings = b.fetch_mantu(w.Source("mantu", "mantu"), 5)
        self.assertEqual(get.call_count, 2)
        self.assertEqual(
            get.call_args_list[0][0][0], "https://careers.mantu.com/jobs/results?brand%5B%5D=mantu&page=1"
        )
        self.assertIn("&page=2", get.call_args_list[1][0][0])
        self.assertEqual(len(postings), 3)

    def test_resolves_a_job_link(self):
        for url in ("https://careers.mantu.com/brands/mantu/jobs/45456",
                    "https://careers.mantu.com/brands/mantu/jobs/global-ai-lead-f-m-x-45456"):
            self.assertEqual(str(w.resolve_url(url, fetch=False)), "mantu:mantu")



ITJOBS_PAGE = """
<ul class="list-unstyled listing">
<li class="first"><a title="Northwind" href="/empresa/northwind"><img/></a>
 <div class="list-title"><a class="title" title="Strategy Manager" href="/oferta/518192/strategy-manager">Strategy Manager</a></div>
 <div class="list-name"><a title="Northwind" href="/empresa/northwind">Northwind</a></div>
 <div class="list-details"> Lisboa <!-- Full-time --> H&iacute;brido </div></li>
<li ><a href="/empresa/other">Other</a>
 <div class="list-title"><a class="title" href="/oferta/1/mentions-northwind">Mentions Northwind</a></div></li>
</ul><a href="?q=northwind&amp;page=2">2</a>
"""


class TestItjobs(unittest.TestCase):
    def test_keeps_only_rows_for_the_company(self):
        postings = b.parse_itjobs(ITJOBS_PAGE, "northwind")
        self.assertEqual([p.title for p in postings], ["Strategy Manager"])
        self.assertEqual(postings[0].location, "Lisboa Híbrido")
        self.assertEqual(postings[0].url, "https://www.itjobs.pt/oferta/518192/strategy-manager")

    def test_fetch_follows_pages_with_the_crawl_delay(self):
        delays = []
        with mock.patch.object(b, "_request", side_effect=[ITJOBS_PAGE, "<ul></ul>"]) as get:
            postings = b.fetch_itjobs(w.Source("itjobs", "northwind"), 5, sleep=delays.append)
        self.assertEqual(len(postings), 1)
        self.assertEqual(get.call_count, 2)
        self.assertEqual(delays, [b.ITJOBS_CRAWL_DELAY])

    def test_resolves_a_company_page_and_an_offer_page(self):
        self.assertEqual(str(w.resolve_url("https://www.itjobs.pt/empresa/northwind", fetch=False)), "itjobs:northwind")
        source = b.resolve_itjobs(
            "https://www.itjobs.pt/oferta/515071/x", '<a href="/empresa/northwind">Northwind</a>'
        )
        self.assertEqual(str(source), "itjobs:northwind")


class TestLocalConnectors(unittest.TestCase):
    LOCAL = '''
from jobtrack_watch import Posting, Source

def fetch_acme(source, timeout):
    return [Posting(id="1", title="Head of Strategy", url="https://acme.example/jobs/1", location="Porto", posted=None)]

def resolve_acme(url):
    return Source("acme", "acme") if "acme.example" in url else None

FETCHERS = {"acme": fetch_acme}
URL_RESOLVERS = [resolve_acme]
'''

    def setUp(self):
        self.patches = [
            mock.patch.dict(jobtrack_boards.FETCHERS),
            mock.patch.dict(jobtrack_watch.ADAPTERS),
            mock.patch.object(jobtrack_watch, "VENDORS", jobtrack_watch.VENDORS),
            mock.patch.object(jobtrack_boards, "_LOCAL_URL_RESOLVERS", []),
            mock.patch.object(jobtrack_boards, "_LOCAL_PAGE_RESOLVERS", []),
        ]
        for patch in self.patches:
            patch.start()
        self.addCleanup(lambda: [patch.stop() for patch in reversed(self.patches)])

    def test_no_file_is_a_no_op(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.assertEqual(jobtrack_boards.load_local_connectors(tmp), [])

    def test_registers_vendor_and_resolver(self):
        with tempfile.TemporaryDirectory() as tmp:
            with open(os.path.join(tmp, "connectors_local.py"), "w", encoding="utf-8") as handle:
                handle.write(self.LOCAL)
            self.assertEqual(jobtrack_boards.load_local_connectors(tmp), ["acme"])
        self.assertIn("acme", jobtrack_watch.VENDORS)
        self.assertIn("acme", jobtrack_watch.ADAPTERS)
        source = jobtrack_boards.resolve_from_url("https://acme.example/careers")
        self.assertEqual((source.vendor, source.slug), ("acme", "acme"))
        postings = jobtrack_boards.FETCHERS["acme"](source, 5)
        self.assertEqual(postings[0].title, "Head of Strategy")

    def test_clash_with_builtin_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            with open(os.path.join(tmp, "connectors_local.py"), "w", encoding="utf-8") as handle:
                handle.write("FETCHERS = {'greenhouse': lambda s, t: []}\n")
            with self.assertRaises(ValueError):
                jobtrack_boards.load_local_connectors(tmp)


if __name__ == "__main__":
    unittest.main()


class TestThriveApply(unittest.TestCase):
    SLUG = "teleperformance.thrive-apply.thriveiq.com"
    PAYLOAD = json.loads(fixture("thriveapply_job_postings.json"))

    def test_parses_listed_roles(self):
        postings = b.parse_thriveapply(self.PAYLOAD, self.SLUG)
        self.assertEqual(
            [p.id for p in postings],
            ["59bc799ad030cde37ee5b4e2", "4ed8ca3f8a98f943753e5415", "80e4e33ad14211a618756759"],
        )
        self.assertEqual(postings[0].title, "Director, Talent Acquisition")
        self.assertEqual(postings[0].url, "https://teleperformance.thrive-apply.thriveiq.com/59bc799ad030cde37ee5b4e2")
        self.assertEqual(postings[0].location, "Canada")
        self.assertEqual(postings[0].posted, "2026-11-13T22:43:45.460Z")
        self.assertEqual(postings[1].location, "Gurgaon, India")

    def test_fetch_reads_the_public_postings_endpoint(self):
        with mock.patch.object(b, "_request", return_value=json.dumps(self.PAYLOAD)) as request:
            postings = b.fetch_thriveapply(w.Source("thriveapply", self.SLUG), 5)
        self.assertEqual(
            request.call_args[0][0], "https://teleperformance.thrive-apply.thriveiq.com/api/v1/public/job_postings"
        )
        self.assertEqual(len(postings), 3)

    def test_an_old_thriveapp_ly_slug_reads_the_new_host(self):
        with mock.patch.object(b, "_request", return_value=json.dumps(self.PAYLOAD)) as request:
            postings = b.fetch_thriveapply(w.Source("thriveapply", "teleperformance.thriveapp.ly"), 5)
        self.assertEqual(
            request.call_args[0][0], "https://teleperformance.thrive-apply.thriveiq.com/api/v1/public/job_postings"
        )
        self.assertTrue(postings[0].url.startswith("https://teleperformance.thrive-apply.thriveiq.com/"))

    def test_a_payload_without_postings_is_an_adapter_error(self):
        with mock.patch.object(b, "_request", return_value="{}"):
            with self.assertRaises(w.AdapterError):
                b.fetch_thriveapply(w.Source("thriveapply", self.SLUG), 5)

    def test_resolves_new_and_old_job_links_to_the_new_host(self):
        for url in ("https://teleperformance.thrive-apply.thriveiq.com/c54ce7e53d8613123a4634fa",
                    "https://teleperformance.thriveapp.ly/job/576"):
            self.assertEqual(str(w.resolve_url(url, fetch=False)), "thriveapply:" + self.SLUG)


class TestDeel(unittest.TestCase):
    JOBS = [
        {"id": 0, "attributes": {
            "ashby_id": "adeab841-9916-4c21-973f-733f2d3377d2", "title": "Senior Director, Operations",
            "location_name": "United Kingdom", "is_listed": True,
            "ashby_published_date": "2026-07-24T10:32:32.792Z",
            "compensation_tier_summary": "$$170,000 - $200,000 USD",
            "all_locations": ["United Kingdom", "Ireland", "Portugal", "Spain"]}},
        {"id": 0, "attributes": {
            "ashby_id": "8c6883db-c84e-4c75-ae99-d72d4fbf7cad", "title": "Account Executive, Mid-Market | Norway ",
            "location_name": "Sweden", "is_listed": True, "ashby_published_date": "2026-10-22T15:37:26.960Z"}},
        {"id": 0, "attributes": {"ashby_id": "00000000-0000-0000-0000-000000000000", "title": "Hidden",
                                 "is_listed": False}},
    ]

    def page(self, jobs):
        # The real page splits its server-components payload over many
        # self.__next_f.push chunks, each a JS string literal.
        flight = '1:{"__component":"product.career-job-listing","jobs":' + json.dumps(jobs) + "}\n"
        half = len(flight) // 2
        return "".join(
            '<script>self.__next_f.push([1,{}])</script>'.format(json.dumps(part))
            for part in (flight[:half], flight[half:])
        )

    def test_parses_listed_roles_from_the_page(self):
        postings = b.parse_deel(b._deel_jobs(self.page(self.JOBS)), "www.deel.com")
        self.assertEqual([p.id for p in postings],
                         ["adeab841-9916-4c21-973f-733f2d3377d2", "8c6883db-c84e-4c75-ae99-d72d4fbf7cad"])
        self.assertEqual(postings[0].url,
                         "https://www.deel.com/careers/job/adeab841-9916-4c21-973f-733f2d3377d2/")
        self.assertEqual(postings[0].location, "United Kingdom; Ireland; Portugal; Spain")
        self.assertEqual(postings[0].posted, "2026-07-24")
        self.assertEqual(postings[1].location, "Sweden")
        self.assertEqual(postings[1].title, "Account Executive, Mid-Market | Norway")

    def test_fetch_reads_the_careers_page(self):
        with mock.patch.object(b, "_request", return_value=self.page(self.JOBS)) as request:
            postings = b.fetch_deel(w.Source("deel", "www.deel.com"), 5)
        self.assertEqual(request.call_args[0][0], "https://www.deel.com/careers/")
        self.assertEqual(len(postings), 2)

    def test_a_page_without_the_job_list_is_an_adapter_error(self):
        with mock.patch.object(b, "_request", return_value="<html></html>"):
            with self.assertRaises(w.AdapterError):
                b.fetch_deel(w.Source("deel", "www.deel.com"), 5)

    def test_resolves_job_links(self):
        for url in ("https://www.deel.com/careers/job/adeab841-9916-4c21-973f-733f2d3377d2/?source=linkedin",
                    "https://jobs.deel.com/deel/job-details/adeab841-9916-4c21-973f-733f2d3377d2/application",
                    "https://www.deel.com/careers/"):
            self.assertEqual(str(w.resolve_url(url, fetch=False)), "deel:www.deel.com")
        self.assertIsNone(b.resolve_deel("https://www.deel.com/pricing/"))


class TestTechTree(unittest.TestCase):
    SLUG = "jobs.techtree.dev"
    # Two cards as the board's home page renders them, trimmed.
    PAGE = (
        '<div><a class="group block rounded-xl bg-card p-4" href="/job/09f59879-2b6d-47e1-88ac-999de6eba245">'
        '<div class="flex items-start gap-3"><img src="x.svg" alt="TechTree&#x27;s client" class="shrink-0"/>'
        '<div class="min-w-0 flex-1"><h3 class="text-[15px] font-semibold leading-snug text-foreground">'
        'Operational Excellence Director - CIO Office &amp; Transformation</h3>'
        '<p class="mt-1 truncate text-sm text-muted-foreground">TechTree&#x27;s client</p></div></div>'
        '<div class="mt-3 flex"><div class="flex min-w-0 items-center gap-3">'
        '<span class="min-w-0 truncate text-foreground">Porto</span></div>'
        '<div class="flex"><span data-skill="true" class="inline-flex rounded-md bg-muted">IT Transformation</span>'
        '</div></div></a>'
        '<a class="group block rounded-xl bg-card p-4" href="/job/d3aeee51-47b2-4068-8d25-1acf1f6f437d">'
        '<h3 class="text-[15px] font-semibold text-foreground">Performance Marketer (GTM)</h3>'
        '<span class="min-w-0 truncate text-foreground">Europe (remote)</span></a>'
        '<a href="/job/d3aeee51-47b2-4068-8d25-1acf1f6f437d">Apply</a></div>'
    )

    def test_parses_role_cards(self):
        postings = b.parse_techtree(self.PAGE, self.SLUG)
        self.assertEqual([p.id for p in postings],
                         ["09f59879-2b6d-47e1-88ac-999de6eba245", "d3aeee51-47b2-4068-8d25-1acf1f6f437d"])
        self.assertEqual(postings[0].title, "Operational Excellence Director - CIO Office & Transformation")
        self.assertEqual(postings[0].url, "https://jobs.techtree.dev/job/09f59879-2b6d-47e1-88ac-999de6eba245")
        self.assertEqual(postings[0].location, "Porto")
        self.assertEqual(postings[1].location, "Europe (remote)")

    def test_fetch_reads_the_home_page(self):
        with mock.patch.object(b, "_request", return_value=self.PAGE) as request:
            postings = b.fetch_techtree(w.Source("techtree", self.SLUG), 5)
        self.assertEqual(request.call_args[0][0], "https://jobs.techtree.dev/")
        self.assertEqual(len(postings), 2)

    def test_a_page_without_job_cards_is_an_adapter_error(self):
        with mock.patch.object(b, "_request", return_value="<html></html>"):
            with self.assertRaises(w.AdapterError):
                b.fetch_techtree(w.Source("techtree", self.SLUG), 5)

    def test_resolves_job_links(self):
        for url in ("https://jobs.techtree.dev/job/09f59879-2b6d-47e1-88ac-999de6eba245?application_source=linkedin",
                    "https://jobs.techtree.dev/"):
            self.assertEqual(str(w.resolve_url(url, fetch=False)), "techtree:jobs.techtree.dev")
        self.assertIsNone(b.resolve_techtree("https://techtree.dev/"))
