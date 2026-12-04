import unittest

from jev_router.evolution.classifier import classify_first_answer, RUBRIC_VERSION


class ClassifierTests(unittest.TestCase):
    def test_correction_after_initial_thank_you_is_rejected(self):
        result = classify_first_answer([
            "Thanks!",
            "Actually wait, this is wrong -- can you fix it?",
        ])
        self.assertEqual(result.label, "rejected_rework")
        self.assertEqual(result.reason_code, "explicit_correction_requested")
        self.assertFalse(result.positive_reasoning)
        self.assertEqual(result.rubric_version, RUBRIC_VERSION)

    def test_approval_after_revision_does_not_credit_the_original_answer(self):
        result = classify_first_answer([
            "This is wrong, the totals don't add up, please redo it.",
            "Perfect, that works now, thanks!",
        ])
        # The second message approves the REVISION, not the first delivered answer.
        self.assertEqual(result.label, "rejected_rework")
        self.assertEqual(result.reason_code, "explicit_correction_requested")

    def test_genuinely_new_topic_is_unknown(self):
        result = classify_first_answer([
            "Separately, can you also set up a cron job for the nightly backup?",
        ])
        self.assertEqual(result.label, "unknown")

    def test_quoted_praise_is_excluded_not_counted(self):
        result = classify_first_answer([
            "> that works great, thanks!",
        ])
        self.assertEqual(result.label, "unknown")
        self.assertEqual(result.reason_code, "no_admissible_signal")

    def test_silence_is_unknown(self):
        result = classify_first_answer([])
        self.assertEqual(result.label, "unknown")
        self.assertEqual(result.reason_code, "silence_no_followup")

    def test_makes_sense_but_wrong_is_rejected_with_positive_reasoning_turkish(self):
        result = classify_first_answer([
            "Mantıklı ama yanlış, bir daha dener misin?",
        ])
        self.assertEqual(result.label, "rejected_rework")
        self.assertTrue(result.positive_reasoning)
        self.assertEqual(result.reason_code, "reasoning_praised_but_result_rejected")

    def test_makes_sense_but_wrong_english_equivalent(self):
        result = classify_first_answer([
            "That makes sense but it's wrong, the edge case still fails.",
        ])
        self.assertEqual(result.label, "rejected_rework")
        self.assertTrue(result.positive_reasoning)

    def test_devam_alone_is_unknown_not_acceptance(self):
        result = classify_first_answer(["devam"])
        self.assertEqual(result.label, "unknown")
        self.assertFalse(result.positive_reasoning)

    def test_continue_alone_english_is_unknown(self):
        result = classify_first_answer(["Go ahead, continue."])
        self.assertEqual(result.label, "unknown")

    def test_ambiguous_reference_abstains(self):
        result = classify_first_answer([
            "Hangisi doğruydu, hangisini kullanmalıyım?",
        ])
        self.assertEqual(result.label, "abstain")
        self.assertEqual(result.reason_code, "ambiguous_reference")

    def test_ambiguous_reference_english(self):
        result = classify_first_answer([
            "Wait, which one is right -- that one?",
        ])
        self.assertEqual(result.label, "abstain")

    def test_explicit_unambiguous_acceptance(self):
        result = classify_first_answer(["Perfect, that's correct, thank you!"])
        self.assertEqual(result.label, "accepted")
        self.assertEqual(result.reason_code, "explicit_unambiguous_endorsement")
        self.assertFalse(result.positive_reasoning)

    def test_positive_reasoning_alone_is_not_an_extra_acceptance_vote(self):
        result = classify_first_answer(["Good reasoning, makes sense."])
        self.assertEqual(result.label, "unknown")
        self.assertTrue(result.positive_reasoning)

    def test_duplicate_redelivery_of_same_message_counted_once(self):
        result = classify_first_answer([
            "Thanks, that works!",
            "Thanks, that works!",
        ])
        self.assertEqual(result.label, "accepted")

    def test_tool_result_marker_excluded(self):
        result = classify_first_answer([
            "[TOOL_RESULT] build succeeded",
        ])
        self.assertEqual(result.label, "unknown")
        self.assertEqual(result.reason_code, "no_admissible_signal")

    def test_rubric_version_present_on_every_result(self):
        for messages in ([], ["thanks"], ["yanlış"], ["devam"], ["hangisi?"]):
            self.assertEqual(classify_first_answer(messages).rubric_version, "v1")

    def test_as_dict_shape(self):
        d = classify_first_answer(["thanks, perfect"]).as_dict()
        self.assertEqual(set(d), {"label", "positive_reasoning", "reason_code", "rubric_version"})


if __name__ == "__main__":
    unittest.main()
