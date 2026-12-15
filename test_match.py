"""Offline accuracy tests for bot.py (matching, dynamic rules, search plan, discovery, alert content). Run: python test_match.py"""
import sys, unittest
sys.argv = ["bot.py", "--dry"]
import bot
sys.argv = sys.argv[:1]

JAVA = {"skills": ["java", "spring boot", "microservices", "postgresql"], "exp": [3, 4], "locs": ["india", "remote"]}


def ev(title, desc="", loc="Bengaluru, India", user=JAVA):
    regs = {s: bot.skill_re(s) for s in user["skills"]}
    return bot.evaluate(dict(title=title, desc=desc, loc=loc, company="x"), user, regs)


class Accuracy(unittest.TestCase):
    def ok(self, *a, **k):
        r, why = ev(*a, **k); self.assertIsNotNone(r, why)

    def no(self, reason, *a, **k):
        r, why = ev(*a, **k); self.assertIsNone(r); self.assertEqual(why, reason)

    def test_relevant_titles_pass(self):
        self.ok("Java Developer"); self.ok("Backend Engineer (Java, Spring Boot)")

    def test_other_stack_title_rejected(self):
        self.no("other-stack", "Senior Software Engineer - GoLang", "We use Java and Go. Java Spring Boot knowledge a plus")
        self.no("other-stack", "Python Developer", "java java spring boot")

    def test_qa_and_business_roles_rejected(self):
        self.no("not-a-dev-role", "Senior QA Engineer II", "java microservices java")
        self.no("not-a-dev-role", "Sales Engineer", "java java")
        r, _ = ev("QA Automation Engineer", "selenium java", user={**JAVA, "skills": ["java", "selenium", "qa"]}); self.assertIsNotNone(r)

    def test_single_description_mention_is_not_enough(self):
        self.no("weak-skill-match", "Software Engineer", "Nice to have: Java.")
        self.ok("Software Engineer", "Build services in Java and Spring Boot. Java experience required. Microservices.")

    def test_seniority_and_levels(self):
        self.no("seniority", "Java Engineering Manager"); self.ok("Lead Java Engineer", "Java Spring Boot"); self.ok("Software Engineer III - Java", "Java Spring Boot")
        self.no("seniority", "Senior Java Developer", "Java Spring Boot")          # 'Senior' + no stated years
        self.ok("Senior Java Developer", "Java Spring Boot. 3-5 years of experience.")

    def test_years_parser_ignores_company_history(self):
        self.ok("Java Developer", "We have been in business for 20 years. Over the last 15 years we grew. 3+ years of experience in Java.")
        self.no("experience", "Java Developer", "Minimum 8 years of experience in Java development")

    def test_minimum_years_gets_no_tolerance(self):
        # Ajaib case: "Minimum 6 years" must not reach a 3-4 year profile
        self.no("experience", "Java Developer", "Minimum 6 years of experience in Java development. Spring Boot.")
        self.no("experience", "Java Developer", "At least 6 years of hands-on experience in Java. Spring Boot.")
        self.no("experience", "Java Developer", "Java Spring Boot. 7+ years of experience.")           # 3 above the range, still too far
        self.ok("Java Developer", "Java Spring Boot. 6+ years of experience preferred.")             # up to 2 above, soft wording: allowed
        self.no("experience", "Java Developer", "Java Spring Boot. 6 to 9 years of experience required.")   # explicit range starting above the top
        self.no("not-a-dev-role", "Technical Consultant - Java L3 Support", "Java Spring Boot. 3 years of experience.")
        self.ok("Java Developer", "Minimum 4 years of experience in Java. Spring Boot.")             # exactly the top of the range

    def test_experience_matrix(self):
        """posting wording -> does a 3-4 year profile get it?"""
        reject = ["Minimum 6 years of experience", "At least 5 years of hands-on experience", "6+ years of experience", "0-2 years of experience",
                  "0-1 years experience", "8-10 years of experience", "10+ years experience required", "six years of experience required",
                  "Minimum six years of experience", "Must have 5+ years of experience; 2-3 years with Kafka"]
        accept = ["5+ years of experience preferred", "3-5 years of experience", "2-4 years of relevant experience", "1-3 years of experience",
                  "2-3 years of experience", "Minimum 4 years of experience", "Experience: 4 years", "4 yrs experience in backend", "three to five years of experience",
                  "Experience: 3 - 6 yrs", "We are a 15 year old company. 3+ years of experience in Java", "No experience stated here"]
        for t in reject:
            self.assertIsNone(bot.years_fit(t, 3, 4), t)
        for t in accept:
            self.assertIsNotNone(bot.years_fit(t, 3, 4), t)

    def test_audit_findings_from_live_postings(self):
        # Sutherland: "Min. 1 yrs to max of 2 yrs" is a junior role -> not for 3-4 years
        self.no("experience", "Java Developer", "Java Spring Boot. Experience Min. 1 yrs to max of 2 yrs experience in Software development")
        # Senior title + 5+ years is beyond a 3-4 year profile (no tolerance for Senior titles)
        self.no("experience", "Senior Java Developer", "Java Spring Boot. 5+ years of professional software experience")
        # the alert tells what the POSTING asks, not just the user's range
        r, _ = ev("Java Developer", "Java Spring Boot. Experience: 4-6 Years"); self.assertEqual(r[0], "asks 4-6 yrs (you: 3-4)")
        r, _ = ev("Java Developer", "Java Spring Boot. 3+ years of experience"); self.assertEqual(r[0], "asks 3+ yrs (you: 3-4)")

    def test_location(self):
        self.no("location", "Java Developer", loc="Austin, USA")
        self.ok("Java Developer", loc="Remote - India")


class Dynamic(unittest.TestCase):
    def test_skill_variants_generated_for_any_skill(self):
        v = bot.skill_variants("Spring Boot"); self.assertTrue({"springboot", "spring-boot"} <= v)
        self.assertTrue({"nodejs", "node js"} <= bot.skill_variants("node.js"))
        self.assertIn("microservice", bot.skill_variants("microservices"))
        self.assertNotIn("net", bot.skill_variants(".net"))               # leading-dot skills are not split into a bare word
        rx = bot.skill_re("kafka"); self.assertTrue(rx.search("Apache Kafka streams")); self.assertFalse(rx.search("kafkaesque"))

    def test_users_own_skills_join_the_vocabulary(self):
        bot.set_vocab([{"skills": ["zig"]}])
        try:
            self.assertTrue(bot.TECH_RX.search("Senior Zig Engineer"))
        finally:
            bot.set_vocab()
        self.assertIsNone(bot.TECH_RX.search("Senior Zig Engineer"))

    def test_locations_come_from_groups_not_code(self):
        uk = {**JAVA, "locs": ["united kingdom"]}
        self.assertIsNotNone(ev("Java Developer", loc="London, UK", user=uk)[0])
        self.assertIsNone(ev("Java Developer", loc="Pune, India", user=uk)[0])
        self.assertTrue(bot.loc_match("Pune", ["india"])); self.assertTrue(bot.loc_match("Navi Mumbai", ["mumbai"]))

    def test_search_plan_is_fair_and_user_driven(self):
        us = [{"skills": ["java", "spring boot"], "locs": ["pune"]}, {"skills": ["react"], "locs": ["london", "remote"]}]
        plan = bot.search_plan(us, 10)
        self.assertEqual(plan[0], ("java developer", "country", "india")); self.assertEqual(plan[1], ("react developer", "country", "united kingdom"))
        self.assertEqual(bot.country_codes(us, "adzuna"), ["in", "gb"])
        self.assertEqual(bot.search_plan([{"skills": ["go"], "locs": ["remote"]}], 3), [("go developer", None, None)])   # remote-only = global search

    def test_company_slug_candidates(self):
        self.assertEqual(bot.slug_candidates("Acme Technologies Pvt. Ltd"), ["acme"])
        self.assertEqual(bot.slug_candidates("Pocket FM"), ["pocketfm", "pocket-fm"])

    def test_ats_links_reveal_companies(self):
        m = [x.groups() for x in bot.ATS_URL.finditer("https://job-boards.greenhouse.io/Acme/jobs/1 https://jobs.lever.co/foo-bar/xyz")]
        self.assertEqual(m, [("Acme", None, None), (None, "foo-bar", None)])

    def test_salary_and_work_mode_and_alert_content(self):
        self.assertEqual(bot.money(1000000, 1800000, "INR", "yr"), "₹10L-18L/yr")
        self.assertIn("₹", bot.find_salary("CTC: ₹12 - 18 LPA based on experience")); self.assertEqual(bot.find_salary("no pay info"), "")
        j = dict(title="Java Developer", loc="Hybrid - Pune", desc="x", company="acme", url="u", salary="₹10L-18L/yr", date=bot.datetime.now(bot.timezone.utc))
        t = bot.fmt(j, "3-4 yrs fit", ["java", "spring boot"], 82, (), ["kafka", "aws"])
        for bit in ("Match 82%", "Hybrid", "₹10L-18L/yr", "Also asks: kafka, aws"):
            self.assertIn(bit, t)
        regs = {s: bot.skill_re(s) for s in JAVA["skills"]}
        self.assertEqual(bot.also_asks(dict(desc="We use Kafka, Kafka and java"), regs), ["kafka"])      # own skills are never listed


class NoRepeats(unittest.TestCase):
    def test_same_role_from_two_sources_is_one_job(self):
        a = dict(id="gh:mongodb:123", company="mongodb", title="Application Engineer")
        b = dict(id="wk:999", company="MongoDB, Inc.".replace(", Inc.", ""), title="Application  engineer")
        self.assertEqual(bot.ckey(a), bot.ckey(b))                                   # different ids, same role -> same key
        self.assertNotEqual(bot.ckey(a), bot.ckey(dict(id="x", company="mongodb", title="Senior Application Engineer")))

    def test_sent_state_survives_profile_edits(self):
        src = open(bot.BASE / "worker" / "worker.js", encoding="utf-8").read()
        self.assertNotIn('u.sent = "[]"', src)                                       # editing skills/exp/locations never wipes history
        self.assertNotIn("sent=excluded.sent", src)                                  # profile saves never overwrite it with a stale copy


class DedupeSkills(unittest.TestCase):
    def test_spelling_variants_are_one_skill(self):
        keys = [bot.skill_key(x) for x in ["Spring Boot", "springboot", "spring-boot", "microservice", "Microservices", "node.js", "nodejs"]]
        self.assertEqual(len(set(keys[:3])), 1); self.assertEqual(len(set(keys[3:5])), 1)
        self.assertNotEqual(bot.skill_key("java"), bot.skill_key("javascript")); self.assertNotEqual(bot.skill_key("c++"), bot.skill_key("c"))
        self.assertNotEqual(bot.skill_key("sql"), bot.skill_key("postgresql"))


class OpenFeeds(unittest.TestCase):
    def test_hn_hiring_post_becomes_a_job(self):
        c = {"objectID": "123", "created_at": "2026-12-10T10:00:00Z",
             "comment_text": "Acme Labs | Backend Engineer (Java) | Bengaluru, India / Remote | Full-time<p>We use Java, Spring Boot and Kafka. 3+ years of experience."}
        j = bot.hn_job(c)
        self.assertEqual((j["company"], j["title"]), ("Acme Labs", "Backend Engineer (Java)"))
        self.assertIn("Bengaluru", j["loc"]); self.assertTrue(j["url"].endswith("id=123")); self.assertIsNotNone(j["date"])
        u = {"chat": "1", "skills": ["java", "spring boot"], "exp": [3, 4], "locs": ["india"], "sent": []}
        self.assertIsNotNone(bot.evaluate(j, u, {s: bot.skill_re(s) for s in u["skills"]})[0])
        self.assertIsNone(bot.hn_job({"objectID": "1", "comment_text": "hi"}))


class JoobleFeed(unittest.TestCase):
    def test_parses_response_and_stops_on_quota(self):
        import io, json as _j, urllib.error
        from unittest import mock
        body = {"jobs": [{"title": "Java <b>Developer</b>", "location": "Hyderabad", "snippet": "Spring Boot &nbsp; 3 years experience", "salary": "", "source": "x",
                          "link": "https://jooble.org/desc/1", "company": "Acme", "updated": "2026-12-10T00:00:00.0000000", "id": 123},
                         {"title": "dup", "link": "https://jooble.org/desc/1", "id": 123}]}
        class R(io.BytesIO):
            pass
        with mock.patch.object(bot, "JOOBLE_KEY", "k"), mock.patch("urllib.request.urlopen", return_value=R(_j.dumps(body).encode())), mock.patch("time.sleep"):
            jobs = list(bot.fetch_jooble([("java developer", "country", "india")]))
        self.assertEqual(len(jobs), 1); j = jobs[0]
        self.assertEqual((j["id"], j["title"], j["company"]), ("jb:123", "Java Developer", "Acme"))
        self.assertEqual(j["date"].year, 2026); self.assertIsNotNone(j["date"].tzinfo)
        err = urllib.error.HTTPError("u", 429, "quota", {}, None)
        with mock.patch.object(bot, "JOOBLE_KEY", "k"), mock.patch("urllib.request.urlopen", side_effect=err) as m, mock.patch("time.sleep"):
            self.assertEqual(list(bot.fetch_jooble([("a", "country", "india"), ("b", "country", "india")])), [])
            self.assertEqual(m.call_count, 1)             # stopped after the first 429


class BigSkillList(unittest.TestCase):
    def test_huge_profile_still_needs_a_real_match(self):
        sk = ["java", "spring boot", "kafka", "azure", "docker", "jenkins", "react", "css", "mysql", "postgresql", "aws", "kubernetes", "terraform", "sql"]
        u = {"chat": "1", "skills": sk, "exp": [3, 5], "locs": ["india"], "sent": []}
        regs = {x: bot.skill_re(x) for x in sk}
        weak = dict(title="Platform Engineer", desc="We use docker and kubernetes daily. 3 years of experience.", loc="Bangalore, India")
        self.assertEqual(bot.evaluate(weak, u, regs)[1], "low-match")
        good = dict(title="Java Developer", desc="Java, Spring Boot, Kafka on Azure. 3-5 years of experience.", loc="Bangalore, India")
        self.assertEqual(bot.evaluate(good, u, regs)[1], "ok")


if __name__ == "__main__":
    unittest.main(verbosity=1)
