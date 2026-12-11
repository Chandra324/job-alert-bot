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
        self.no("seniority", "Staff Java Engineer"); self.no("seniority", "Software Engineer III - Java")
        self.no("seniority", "Senior Java Developer", "Java Spring Boot")          # 'Senior' + no stated years
        self.ok("Senior Java Developer", "Java Spring Boot. 3-5 years of experience.")

    def test_years_parser_ignores_company_history(self):
        self.ok("Java Developer", "We have been in business for 20 years. Over the last 15 years we grew. 3+ years of experience in Java.")
        self.no("experience", "Java Developer", "Minimum 8 years of experience in Java development")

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


if __name__ == "__main__":
    unittest.main(verbosity=1)
