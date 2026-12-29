"""Suggest an outcome for a broker's reply. Rules only: no network, tools or stored state.

Email text is untrusted. The result is a suggestion with a verbatim quote for a person to
review, or None. A completed outcome needs an explicit statement that it already happened.
"""

import base64
import binascii
import quopri
import re
import unicodedata
from html.parser import HTMLParser

MAX_PART_BYTES = 256 * 1024
MAX_TEXT = 12000
MAX_QUOTE = 240
RULES = 6  # Raise this when the rules change, so that unclear replies are read again.

def _rx(*patterns):
    return re.compile("|".join(f"(?:{pattern})" for pattern in patterns), re.I)


# Completed outcomes use an allowlist. The whole sentence has to fit one of these forms, so any
# condition, exception or detail they do not cover makes the rules abstain.
ADVERB = r"(?:(?:now|already|also|since|successfully|permanently|fully|therefore|today|just) )*"
NOUN = r"(?:data|details|information|records?|profiles?|listings?|entry|entries|account)"
THINGS = rf"(?:(?:personal|contact|full|entire|associated|related|business) )*{NOUN}(?:,? and (?:all )?(?:(?:personal|contact|associated|related) )*{NOUN})*"
HAVE = rf"(?:we|i|our team)(?:'ve| have| has)? {ADVERB}"
BEEN = rf"(?:(?:has|have) {ADVERB}been|was|were) {ADVERB}"
ERASED = r"(?:deleted|erased|removed|wiped|purged|destroyed|taken down)"
WE_HELD = r"(?:that )?(?:we|i) (?:held|had|hold|have) (?:on|about|for) you"
YOU = r"(?:about|on|for|of|relating to|regarding|concerning|associated with|linked to|matching)"
YOURS = r"(?:you|your (?:personal )?(?:details|name|email(?: address)?|information)(?: (?:and|or) (?:email(?: address)?|name|details))?)"
SYSTEMS = r"(?:all |any |all of |any of )?our (?:(?:own|internal|customer|marketing|entire|live) )?(?:systems?|databases?|records|platform|files|website)"
FOLLOWING = r"the following(?: (?:details|information|email(?: address(?:es)?)?))?: ?[\w.+-]+@[\w-]+(?:\.[\w-]+)+"
WHEN = r"(?:on \d{1,2}(?:st|nd|rd|th)? \w+(?: \d{4})?|today|yesterday|this morning|this week)"
AFTERWARDS = r"(?:you |it |they )?(?:will not|cannot|will no longer) [\w' ]{1,80}"
SUPPRESSION = r"(?:suppression|do[- ]not[- ](?:contact|call|email|mail|sell)|opt[- ]?out) (?:list|file|register|database)"
LIST = r"(?:mailing|marketing|contact|distribution|email|prospect) (?:lists?|communications|emails)"
MARKETING = (
    r"(?: (?:from|of|for|in|on|and|or|all|any|our|the|direct|third|party|third-party|data|sharing|marketing|associated|"
    r"profiling|emails?|mailings?|communications?|lists?|future|database|platform))*"
)
# Wider wording for "we hold nothing". Each form below still names the person or says "matching".
KEEP = r"(?:hold|have|store|process|keep)(?: (?:or|and|nor) (?:hold|have|store|process|keep))?"
HELD = rf"(?:(?:personal|contact|associated|related|business) )*{NOUN}(?:,? (?:and|or) (?:(?:personal|contact|associated|related|business) )*{NOUN})*"
OURS = r"(?:in|on|within) (?:any of )?our (?:own |internal |entire )?(?:systems?|databases?|records|platform|files)"
GIVEN = r"(?: (?:that )?you (?:have )?(?:provided|supplied|gave us|sent us)| provided)"
PERSON = rf"(?:{YOURS}|this (?:name|email(?: address)?|person)|the (?:name|email(?: address)?|details|information|identifiers){GIVEN}|(?:the|your) provided (?:name|email(?: address)?|details|information|identifiers))"
MATCHING = rf"(?:{YOU}|with|using|based on|that match(?:es)?)"
# "We do not collect personal email addresses" is only a policy, so it counts only in front of a check of this address.
EMAIL = r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+"
EMAILED = rf"(?:your (?:personal )?email(?: address)?|(?:your email(?: address)? )?{EMAIL}(?: ?[<(\[](?:mailto:)?{EMAIL}[>)\]])?)"
GATHER = r"(?:collect|store|index|hold|keep|process)"
POLICY = (
    rf"(?:[\w.'-]+(?: [\w.'-]+){{0,2}} is an? [\w -]{{1,60}}: )?we do not {GATHER}(?:(?:, | or |, or ){GATHER})* (?:personal|private|consumer) "
    r"email addresses(?: from (?:consumer|personal|free|public) email (?:providers|services)(?: such as \w+(?:(?:, | or | and )\w+){0,3})?)?,? and "
)
PRACTICE = r"(?:legal (?:requirements|obligations)|(?:applicable |data protection )?laws?|(?:the )?gdpr|privacy policy|(?:the )?(?:practices|terms) (?:outlined|described|set out) in our privacy policy)"
POLICY_LINK = r"(?::? ?[(<]*https?://[^\s()<>]+[)>]*)?"
SEARCHED = r"(?:(?:have )?(?:searched|checked|reviewed) our (?:systems|records|databases?)(?: (?:using|for) [\w' ]{1,60})? (?:and|but) )?"
LEAD = (
    r"(?:(?:dear|hi|hello|hey)(?: [\w'.-]+){0,3}, )?"
    r"(?:(?:as (?:you )?requested|following your (?:recent )?(?:request|email|objection)|further to your (?:request|email)|"
    r"in response to your request|having (?:searched|checked) our (?:systems|records|database)|"
    r"(?:based on|using) (?:the )?(?:\w+ ){0,2}(?:identifiers?|information|details|email address) (?:(?:that )?you (?:have )?)?(?:provided|supplied|gave us|sent us)|"
    r"(?:after|following) (?:searching|checking|reviewing|a (?:\w+ )?(?:search|check|review) of) our (?:systems|records|databases?)),? )?"
    r"(?:(?:we|i) (?:" + SEARCHED + r")(?:can |am writing to |are writing to |are pleased to |would like to )?(?:now )?confirm (?:to you )?(?:that )?|"
    r"this (?:email |message |is )?(?:to )?confirms? (?:that )?|please (?:note|be advised) (?:that )?)?"
)
COMPLETED_FORMS = {
    outcome: re.compile(rf"{LEAD}(?:{'|'.join(forms)})[.!]?", re.I)
    for outcome, forms in {
        "deleted": [
            rf"(?:{HAVE}{ERASED} (?:(?:all |all of )?your {THINGS}|(?:all |all of )?(?:the )?{THINGS} {WE_HELD}|everything {WE_HELD})"
            rf"|(?:all (?:of )?)?your {THINGS} {BEEN}{ERASED}"
            rf"|all (?:the )?{THINGS} (?:{WE_HELD}|{YOU} (?:you|[\w.+-]+@[\w.-]+\w)) {BEEN}{ERASED})"
            rf"(?:,? (?:from {SYSTEMS}|{WHEN}|as (?:you )?requested|including backups|and {AFTERWARDS}|"
            rf"and we no longer hold any {THINGS} about you))*",
            rf"we no longer (?:hold|have|store) any (?:of your )?{THINGS}(?: {YOU} you)?",
            r"your (?:data )?(?:erasure|deletion|removal) request (?:is|has been) (?:now )?completed?",
            rf"{HAVE}completed your (?:data )?(?:erasure|deletion|removal) request",
            rf"your request to exercise your right (?:to|of) (?:erasure|deletion|be forgotten) {BEEN}completed"
            rf"(?: in accordance with (?:our )?{PRACTICE}(?: and (?:our )?{PRACTICE})?{POLICY_LINK})?",
            # Either they held nothing or it is gone.
            rf"{HAVE}(?:processed|completed|actioned) your (?:\w+ )?request,? and,? if any {THINGS} (?:was|were) found "
            rf"(?:associated (?:to|with)|linked to|relating to|matching) (?:{PERSON}|the personal (?:information|details|data){GIVEN}),? (?:it|they) {BEEN}{ERASED}",
            rf"{HAVE}(?:processed|completed|actioned) your (?:\w+ )?request and (?:have )?{ADVERB}{ERASED} (?:all (?:of )?)?your {THINGS}(?: from {SYSTEMS})?",
            rf"your (?:\w+ )?request {BEEN}(?:processed|completed|actioned) and (?:all (?:of )?)?your {THINGS} {BEEN}{ERASED}(?: from {SYSTEMS})?",
            rf"{HAVE}{ERASED} (?:all |any )(?:the )?{THINGS} {YOU} {YOURS}(?: from {SYSTEMS})?",
        ],
        "suppressed": [
            rf"{HAVE}(?:suppressed|opted out|unsubscribed) (?:you|your (?:{THINGS}|email address)){MARKETING}",
            rf"{HAVE}opted you out{MARKETING}",
            rf"(?:you|your (?:{THINGS}|email address)) {BEEN}(?:suppressed|opted out|unsubscribed){MARKETING}(?:,? and {AFTERWARDS})?",
            r"you have (?:now |successfully )*unsubscribed",
            rf"{HAVE}(?:added|registered|placed|put|entered) (?:you|your [\w ]{{1,40}}) (?:to|on|onto|in|with) our (?:marketing )?{SUPPRESSION}(?: so that .*)?",
            rf"your (?:email address\(es\)|[\w ]{{1,40}})(?: provided)? (?:{BEEN}(?:added|registered|placed|put|entered) (?:to|on|onto|in|with)|(?:is|are) now on) our (?:marketing )?{SUPPRESSION}(?: so that .*)?",
            rf"{HAVE}{ERASED} (?:you|your (?:{THINGS}|name|email address)) from (?:all |any )?(?:of )?(?:our |the )?{LIST}",
            rf"your (?:{THINGS}|name|email address) {BEEN}{ERASED} from (?:all |any )?(?:of )?(?:our |the )?{LIST}",
            rf"{HAVE}(?:actioned|processed|applied|upheld) your (?:objection|opt[- ]?out)(?: to{MARKETING})?",
            rf"(?:your preference has been recorded and )?your {THINGS} will no longer be used for (?:direct )?marketing",
        ],
        "no_data": [
            rf"(?:(?:we|i) )?{SEARCHED}(?:(?:we|i) )?(?:do|did|could) not (?:currently )?(?:hold|have|store|process|find|locate) (?:any |a )?(?:matching )?{THINGS} {YOU} {YOURS}(?: (?:in|on|within) {SYSTEMS})?",
            rf"(?:(?:we|i) )?{SEARCHED}(?:(?:we|i) )?(?:hold|have|found|could find) no (?:matching )?{THINGS} {YOU} {YOURS}(?: (?:in|on|within) {SYSTEMS})?",
            rf"(?:we|i)(?:'ve| have) (?:conducted|carried out|completed|done) (?:an? |our )?(?:\w+ )?(?:investigation|search|check|review)(?: to the best of our ability)?,? and (?:have )?found no (?:matching )?{THINGS} {YOU} (?:{YOURS}|{FOLLOWING})",
            rf"(?:we|i) (?:do|did|could) not (?:currently )?(?:{KEEP}|find|locate|identify) any (?:matching )?{HELD} {YOU} {PERSON}(?: {OURS})?",
            rf"(?:we|i) (?:do|did|could) not (?:currently )?(?:{KEEP}|find|locate|identify) any matching {HELD}(?: {OURS})?",
            rf"(?:we|i) (?:currently )?(?:hold|have|found) no (?:matching )?{HELD} {YOU} {PERSON}(?: {OURS})?",
            rf"(?:we|i) (?:currently )?(?:hold|have|found) no matching {HELD}(?: {OURS})?",
            rf"(?:we|i)(?:'ve| have) (?:searched|checked|reviewed) our (?:systems|records|databases?) and (?:have )?(?:found no|(?:did|could) not find any) (?:matching )?{HELD} {YOU} {PERSON}",
            rf"(?:we|i) (?:were|was|are|am) (?:unable|not able) to (?:find|locate|identify) any (?:matching )?{HELD} {YOU} {PERSON}(?: {OURS})?",
            rf"(?:we|i) (?:(?:were|was|are|am) (?:unable|not able) to|(?:do|did|could|can) ?not) (?:find|locate|identify) (?:any|a) (?:matching )?{HELD} {MATCHING} {PERSON}(?: {OURS})?",
            rf"there (?:is|are|was|were) no (?:matching )?{HELD} {YOU} {PERSON}(?: {OURS})?",
            rf"your (?:name|details|email(?: address)?|data|information) (?:is|are) not (?:held |stored |present )?{OURS}",
            rf"(?:{POLICY})?(?:we|i)(?:'ve| have) (?:checked|verified|confirmed) that {EMAILED} is not (?:held |stored |present |listed )?{OURS}",
            rf"(?:we|i) (?:did|do|could) not (?:find|have|locate|identify) any (?:matching )?{HELD} {OURS} (?:that )?match(?:es|ing)? (?:{PERSON}|the data points{GIVEN})",
            r"i(?:'ve| have) had a look and we have no record of you(?: in any of our databases)?",
            rf"(?:we|i) (?:were|was|are|am) (?:unable|not able) to (?:find|locate|identify) (?:any |a )?(?:matching )?{THINGS} {YOU} {YOURS}",
            rf"(?:(?:we|i) )?{SEARCHED}no (?:matching )?{THINGS} (?:was|were|could be) (?:found|located)(?: {YOU} {YOURS})?",
            r"(?:our|a|the) search [\w' ]{0,100}(?:did not (?:return|produce|find) any|returned no|found no) (?:results|matches|records)",
            r"(?:i (?:have )?checked and )?you (?:are not|do not appear) in (?:any of )?our (?:databases?|systems?|records)",
        ],
    }.items()
}
# Polite openings say nothing about the outcome, so they are taken off before the forms are tried. One that sets a
# condition or a doubt ("after you confirm", "I think") is not listed, so the sentence still fails to match.
CHECKED = r"(?:checked|searched|reviewed|looked (?:into|through|in)|investigated|(?:run|ran|carried out|conducted|completed|performed|done) an? (?:\w+ )?(?:search|check|review)|had a look(?: (?:through|in|at))?|gone ahead)"
OPENING = re.compile(
    r"(?:(?:hi|hello|hey|dear)(?: [\w'.-]+){0,3}[,!] "
    r"|(?:thank you|thanks|many thanks)(?: (?:so|very) much)?(?: for (?:your|contacting|reaching|getting|writing|the)\b[\w' -]{0,60})?(?:,(?: and)?| and| -) "
    r"|(?:good news|unfortunately|apologies|great news|regarding your request|with regards? to your request)[,!:] "
    r"|(?:as )?per (?:my|our|your|the) (?:\w+ ){0,2}(?:check|search|review|records|request|email|investigation), "
    r"|(?:after|following|upon|on|based on|according to|having (?:done|completed|conducted|carried out)) (?:(?:a|an|the|our|my|your|further|careful|thorough|full|initial|internal|recent|completed|quick|detailed) )*"
    r"(?:checks?|search|searches|review|reviewing|investigation|records|request|email|checking|searching)"
    r"(?: (?:of|in|through|across) (?:all )?(?:of )?our (?:\w+ )?(?:systems?|databases?|records|files))?, "
    rf"|(?:(?:we|i|our team)(?:'ve| have| has)? )(?:now |just |also )?(?:{CHECKED})(?: (?:this|(?:all |all of )?our (?:\w+ )?(?:systems?|databases?|records|files)|our (?:systems?|databases?|records)|your request|(?:for )?(?:your (?:details|name|e-?mail(?: address)?)(?: and (?:name|e-?mail(?: address)?))?|you)(?: in our (?:systems?|databases?|records))?))?(?: for you)?,? (?:and|but) "
    r"|(?:we|i)(?: can|'d like to| would like to| am writing to| are writing to|'m writing to|'re writing to| am pleased to| are pleased to| are happy to| am happy to|'m happy to|'re happy to| wish to| want to)?(?: now| hereby)? "
    r"(?:confirm|inform you|let you know|advise(?: you)?|notify you|report)(?: to you)?(?: that)? "
    r"|can (?:now )?confirm (?:that )?|(?:we|i) regret to inform you (?:that )?|having (?:now )?(?:checked|searched|looked), |as far as (?:we|i) can (?:see|tell), "
    r"|(?:this (?:email |message |is )?(?:is )?to|just to|to) (?:confirm|let you know|inform you|advise you|notify you)(?: that|,)? "
    r"|(?:our|the) (?:records|search(?:es)?|checks?|systems?) (?:show|shows|showed|indicate|indicates|confirm|confirms|confirmed)(?: that)? "
    r"|(?:please (?:note|be advised|be informed|be assured|rest assured)|rest assured|it (?:looks like|appears)|kindly note)(?: that)? "
    r"|(?:at this time|at present|currently|as of today|to date),? )", re.I)
BLOCKED = r"(?:suppression|do[- ]not[- ](?:contact|call|email|mail|sell)|no[- ]contact|opt[- ]?out|exclusion|unsubscribed?|removal|block(?:ed)?|blacklist|blocklist|deny) ?(?:lists?|file|register|database)?"
AT = rf"(?:{YOU}|under|against|with|using)"
ANYONE = rf"(?:{PERSON}|this (?:particular )?(?:e-?mail(?: address)?|name)|(?:the )?(?:e-?mail(?: address)? |address )?{EMAIL}|the e-?mail(?: address)?(?:{GIVEN}| you(?:'ve| have)? (?:contacted us|wrote|written|emailed us|used) (?:from|with)))"
WITHIN = r"(?:(?:in|on|within|from) (?:any of |all of |all )?our (?:(?:own|internal|entire|current|live|contact|prospect|company) )?(?:systems?|databases?|records|platform|files|side)|on file)"
OF_ANYONE = rf"(?: (?:that (?:is|are|was|were) )?{AT} {ANYONE})"
FROM = rf"(?: (?:from|in) (?:{SYSTEMS}|our (?:current|live|contact|prospect|company|production) (?:systems?|databases?)))"
MORE_FORMS = {
    outcome: re.compile(rf"(?:{'|'.join(forms)})[.!]?", re.I)
    for outcome, forms in {
        "deleted": [
            rf"{HAVE}(?:found|located|identified) your {THINGS},? and (?:(?:we |i )?(?:have |has )?{ADVERB}{ERASED} (?:it|them)|(?:it|they) {BEEN}{ERASED}){FROM}?",
            rf"{HAVE}{ERASED} (?:(?:all |any )(?:of )?(?:the )?{THINGS}{OF_ANYONE}|(?:you|your (?:e-?mail(?: address)?|contact)){FROM}){FROM}?",
            rf"(?:(?:all |any )(?:of )?(?:the )?|the ){THINGS}{OF_ANYONE} {BEEN}{ERASED}{FROM}?",
            rf"(?:you|your (?:e-?mail(?: address)?|contact)) {BEEN}{ERASED}{FROM}",
            rf"your {THINGS} no longer exists? {WITHIN}",
            rf"(?:we|i) (?:can )?confirm the (?:deletion|removal|erasure) of (?:all )?your {THINGS}{FROM}?",
            rf"{HAVE}completed the (?:deletion|removal|erasure) of (?:all )?your {THINGS}{FROM}?",
            rf"the requested {THINGS} {BEEN}{ERASED}{FROM}?",
            rf"(?:all (?:of )?)?your {THINGS} (?:is|are) (?:now |already )?{ERASED}{FROM}",
            rf"(?:all (?:of )?)?your {THINGS} (?:is|are) no longer (?:held |stored |present |available )?(?:in|on|within) {SYSTEMS}",
            rf"your (?:\w+ )?(?:erasure|deletion|removal) request {BEEN}(?:fulfilled|completed?)(?: successfully)?",
            rf"your (?:\w+ )?(?:erasure|deletion|removal) request (?:has|have) (?:now )?been (?:successfully (?:processed|actioned)|(?:processed|actioned) successfully)",
            rf"(?:we|i) have (?:now )?(?:successfully (?:processed|completed|actioned|fulfilled)|fulfilled) your (?:\w+ )?(?:erasure|deletion|removal) request",
            rf"(?:we|i) (?:do not|no longer) (?:hold|have|store) (?:any |your ){THINGS} (?:any ?more|any longer)",
        ],
        "suppressed": [
            rf"{HAVE}opted you out of (?:the |any )?(?:sale|sharing|sale (?:and|or) sharing) of your (?:personal )?(?:data|information)",
            rf"{HAVE}(?:blocked|suppressed|blacklisted) (?:you|your (?:{THINGS}|e-?mail(?: address)?))(?: (?:in|on|from|across) {SYSTEMS})?",
            rf"(?:you|your (?:{THINGS}|e-?mail(?: address)?)) (?:is|are) now (?:suppressed|opted out)(?: (?:in|on|from|across) {SYSTEMS})?",
            rf"(?:you|your (?:{THINGS}|e-?mail(?: address)?)) {BEEN}(?:blocked|suppressed|blacklisted)(?: (?:in|on|from|across) {SYSTEMS})?",
            rf"{HAVE}(?:added|placed|put) (?:you|your (?:{THINGS}|name|e-?mail(?: address)?)) (?:to|on|onto|in) (?:our|the) (?:\w+ )?{BLOCKED}",
            rf"(?:you|your (?:{THINGS}|name|e-?mail(?: address)?)) {BEEN}(?:added|placed|put) (?:to|on|onto|in) (?:our|the) (?:\w+ )?{BLOCKED}",
            rf"you {BEEN}{ERASED} from (?:all |any )?(?:of )?(?:our |the )?{LIST}",
            rf"your (?:\w+ )?(?:opt[- ]?out|unsubscribe) request {BEEN}(?:processed|completed|actioned|fulfilled)(?: successfully)?",
        ],
        "no_data": [
            rf"(?:(?:we|i) )?(?:(?:do|did|could|can|have) ?not (?:currently |actually )?(?:{KEEP}|find|found|see|locate|located|identify|identified)|(?:were|was|are|am) (?:unable|not able) to (?:find|see|locate|identify)) "
            rf"(?:any|a) (?:(?:matching|existing) )?{HELD}{OF_ANYONE}(?: {WITHIN})?",
            r"(?:our|the|this) search (?:returned|found|produced) no (?:results|matches|records) for your (?:name|details|e-?mail(?: address)?)",
            rf"(?:we|i) (?:are|am) not (?:currently )?(?:holding|processing|storing)(?: or (?:holding|processing|storing))? any {HELD}{OF_ANYONE}",
            rf"your {THINGS} (?:is|are) not (?:held|stored|processed)(?: or (?:held|stored|processed))? by us",
            r"(?:(?:we|i) )?(?:found|see) no (?:results|matches|match)(?: for (?:you|your (?:name|details|e-?mail(?: address)?)))?",
            rf"(?:(?:we|i) )?(?:(?:do|did|could|can|have) ?not (?:find|found|see|locate|located|identify|identified)|(?:were|was|are|am) (?:unable|not able) to (?:find|see|locate|identify)) "
            rf"(?:any |a )?(?:matching {HELD}|match(?:es)?(?: for {ANYONE})?)(?: {WITHIN})?",
            rf"(?:(?:we|i) )?(?:do|did|could|can) ?not (?:currently )?(?:have|hold|store|find|see|locate) (?:you|your (?:{THINGS}|name|e-?mail(?: address)?)|{EMAIL}|this e-?mail(?: address)?) {WITHIN}",
            rf"(?:(?:we|i) )?(?:currently )?(?:hold|have|found|see|can find|could find|can see) (?:no|zero) (?:(?:matching|existing) )?{HELD}{OF_ANYONE}(?: {WITHIN})?",
            rf"(?:there (?:is|are|was|were) )?no (?:(?:matching|existing) )?{HELD}{OF_ANYONE}(?: (?:(?:is|are|was|were|could be|has been|have been) )?(?:held|found|stored|located|present|identified))?(?: {WITHIN})?",
            rf"no (?:(?:matching|existing) )?{HELD} (?:is|are|was|were|could be|has been|have been) (?:held|found|stored|located|identified){OF_ANYONE}(?: {WITHIN})?",
            rf"(?:you|your (?:{THINGS}|name|e-?mail(?: address)?)|this e-?mail(?: address)?|{EMAIL}) (?:(?:do|does|did) not (?:currently )?(?:appear|exist|show up)|(?:is|are|was|were) not (?:currently )?(?:held|found|stored|present|listed|included)?|(?:could|can) ?not be (?:found|located)) ?{WITHIN}",
        ],
    }.items()
}
JOINED = re.compile(r",? so (?:that )?(?=(?:we|you|it|they) (?:will|should) )|(?:,|;)? and (?:also )?(?=(?:we|i|you|your|it|have|has|added|placed|put|blocked|suppressed|deleted|removed|erased|opted|unsubscribed|there|no|do|did)\b)", re.I)
AFTER = re.compile(rf"(?:(?:so )?(?:we|you|it|they) )?(?:will not|will no longer|should no longer|should not) (?:be |receive |appear |contact |hear |use |sell |share |process )[\w' ]{{1,80}}[.]?", re.I)


def _is_doubtful(sentence):
    """"You will not be removed" must never pass as a harmless ending."""
    return re.search(r"\b(?:delet|eras|remov|suppress|opted|until|unless|if|but|only|except)", sentence, re.I)


def _completed(sentence):
    """The outcome a sentence reports as already done, or None. Every part of the sentence has to be understood."""
    def outcome(part):
        for forms in (COMPLETED_FORMS, MORE_FORMS):
            for key, form in forms.items():
                if form.fullmatch(part):
                    return key
        return None

    for short, full in (("'ve", " have"), ("'re", " are"), ("'m", " am")):
        sentence = re.sub(rf"\b(we|you|i){short}\b", rf"\1{full}", sentence, flags=re.I)
    sentence = re.sub(r",? so (?:there is )?no further action is (?:needed|required)(?: from you)?(?=[.!]?$)", "", sentence, flags=re.I)
    if re.search(rf"\b(?:not|never|cannot) (?:be )?(?:delet|eras|remov|suppress|stop)", sentence, re.I):
        return None
    for turn in range(6):
        if found := outcome(sentence) or turn and re.match(ERASED, sentence, re.I) and outcome("we have " + sentence):
            return found
        opening = OPENING.match(sentence)
        if not opening:
            break
        sentence = sentence[opening.end():]
    parts = JOINED.split(sentence)
    if not 1 < len(parts) < 5:
        return None
    results = []
    for index, part in enumerate(parts):
        found = outcome(part) or index and (outcome("we have " + part) or outcome("we " + part))
        if not found and not (index and AFTER.fullmatch(part) and not _is_doubtful(part)):
            return None
        results.append(found)
    return next((key for key in ("deleted", "suppressed", "no_data") if key in results), None)


def _own_name(text, company):
    """Read "Acme does not hold" and "Acme's database" as "we do not hold" and "our database"."""
    for name in sorted({company, re.sub(r"\s*\(.*\)|,? (?:Ltd|Limited|Inc|LLC|plc)\.?$", "", company)}, key=len, reverse=True):
        if len(name) < 3:
            continue
        name = rf"\b{re.escape(name)}"
        text = re.sub(name + r"['’]s (?=(?:\w+ )?(?:systems?|databases?|records|platform|files|website)\b)", "our ", text)
        text = re.sub(rf"\b(from|in|on) {name} (?=(?:systems?|databases?|records|platform|files|website)\b)", r"\1 our ", text)
        text = re.sub(rf"\b(from|in|on) {name}(?=[.!]?(?:\s|$))", r"\1 our platform", text)
        for theirs, ours in (("does not", "do not"), ("doesn't", "do not"), ("has", "have"), ("holds", "hold"), ("did not", "did not"), ("no longer holds", "no longer hold")):
            text = re.sub(rf"{name} {theirs}\b", f"we {ours}", text)
    return text


# Text under almost every business email. "If you have received this message in error" is not about the request.
FOOTER = _rx(
    r"^(?:(?:please )?(?:note|notice|disclaimer|confidentiality notice)[:,]? )?(?:this|the|any) (?:(?:contents?|information) (?:of|in|contained in) (?:this )?)?(?:e-?mail|message|communication|transmission)\b.*\b(?:confidential|privileged|intended|addressee|recipient|virus(?:es)?)\b",
    r"^if you (?:are not|have|received|believe)\b.*\b(?:in error|by mistake|intended (?:recipient|addressee)|addressee)\b",
    r"^(?:any )?(?:unauthori[sz]ed )?(?:use|disclosure|copying|distribution|review|dissemination)\b.*\b(?:prohibited|unlawful|forbidden)\b",
    r"\bregistered (?:office|in england|company|number|address)\b",
    r"^please (?:consider|think (?:of|about)) the environment\b",
)
ABOUT_YOU = _rx(rf"\b(?:your|you(?:'re)? in|about you|on you) (?:\w+ )?{NOUN}\b", r"\b(?:we|i) (?:still|also)\b", rf"\b{ERASED}\b.*\byour\b")
# True of any deletion, so these don't cast doubt on one that is already reported.
AFTERCARE = _rx(
    r"^(?:(?:please note|please be aware|note)(?: that)?,? )?(?:it (?:may|can|could|might) take|(?:please )?allow)\b[^.]*\b(?:hours?|days?|weeks?)\b[^.]*\b(?:take effect|(?:fully )?(?:reflected|propagate|update|updated|appear)|search (?:results|engines))\b[^.]*[.]?$",
    r"^(?:(?:please note|please be aware|note)(?: that)?,? )?(?:google|bing|search engines?|cached (?:copies|results|pages|versions))\b[^.]*\b(?:cached?|results|search|copies|show)\b[^.]*[.]?$",
    rf"^(?:(?:please note|please be aware|note|however)(?: that)?,? )?(?:your {THINGS}|you|it) (?:may|could|might) (?:be (?:collected|added|found|listed)|re-?appear|appear) (?:again )?(?:in (?:our \w+|the future|future)|at a later date|if|later)\b[^.]*[.]?$",
)
# A completed outcome is dropped if any other sentence suggests there is more to it.
UNFINISHED = _rx(
    r"\b(?:still|remains?|remaining|on file|restored|reinstated|again|checking|checked|look(?:ing)? into|"
    r"other (?:systems?|address(?:es)?|compan(?:y|ies)|brands?|teams?)|different company|parent company|"
    r"group compan(?:y|ies)|does not apply|in error|by mistake|not yet|however|only)\b",
    r"\bnot (?:been )?(?:happened|completed|deleted|removed|suppressed)\b",
    r"\bwe (?:also |do |will |must |may |need to |have to |are (?:legally )?required to )*(?:hold|keep|retain|store) (?!no\b)",
    r"\b(?:continue to|required to|need to|obliged to) (?:hold|keep|retain|store|process)\b",
)
SUPPRESSION_COPY = _rx(r"\b(?:suppress(?:ion|ed)?|minim(?:um|al)|do[- ]not[- ]contact|opt[- ]?out|record of (?:this|your) request|searches|see(?:ing)? it)\b")
MENTIONS_COMPLETION = _rx(rf"\b(?:{ERASED}|suppressed|unsubscribed|opted out)\b")

# Explaining a right says nothing about this request.
RIGHTS = _rx(rf"^(?:under (?:the )?(?:uk )?[\w ]{{2,40}}, )?you (?:may )?have the right to have your {THINGS} {ERASED}(?: by the controller)?[.]?$")

REFUSED = _rx(
    r"\b(?:unable to|cannot|not able to|will not(?: be)?|decline to|refuse to|not (?:required|obliged) to)"
    r" (?:be )?(?:delet|eras|remov|suppress|comply|fulfil|action your|agree to|grant)",
    r"\brequest (?:has been|is|was) (?:refused|declined|rejected|denied)",
    r"\b(?:refused|declined|rejected|denied) your request",
    r"\bright (?:to|of) (?:erasure|object|be forgotten)\b[^.]{0,20} (?:does|do) not apply",
    r"\bwill (?:be keeping|keep) your (?:data|details|information|record|profile|listing)",
    r"\bwill (?:not take any|take no) (?:further )?action on\b",
)
# An offer to search again with other details. It does not change the answer already given.
OPTIONAL = _rx(
    r"^if you have (?:an?|any|another) (?:(?:other|alternative|different|additional|business|work) )*(?:email|address|name|details|information)\b"
    r"[^.;]*, (?:please|you can|feel free to) (?:submit|send|provide|reply|contact|share|let us know)\b[^.;]*[.]?$",
)
# A request for other details so that they can look again. Optional after "we found nothing", otherwise a request.
SEARCH_AGAIN = _rx(
    r"^(?:please|you can|you may|feel free to) (?:respond|reply|provide|send|share|submit|contact us)\b[^.;]*"
    r"\b(?:additional|alternat(?:e|ive)|another|other|different|further|more) (?:\w+ )?(?:information|details|email|address(?:es)?|name)\b.*"
    r"\bso (?:that )?(?:we|i) (?:may|can|could) (?:try to )?(?:locate|find|search|look)\b[^.;]*[.]?$",
)
CONDITIONAL = _rx(r"\b(?:if|until|unless|without)\b")
ACK = r"(?:respond|reply|get back|be in touch|contact you|write to you|email you|look into|let you know|hear from us)"
PROMISE = _rx(
    rf"\b(?:aim|endeavour|try|hope|expect) to {ACK}",
    rf"\b(?:will|shall|'ll) (?:then |also )?{ACK}",
    r"\b(?:will|shall|'ll) (?:be )?(?:review|investigat|process|consider|delet|eras|remov|suppress)",
)
RECEIPT = _rx(
    r"\b(?:received|receipt of) your (?:\w+ ){0,3}(?:email|message|request|enquiry|query|objection)",
    r"\bautomat(?:ed|ic) (?:response|reply|acknowledge?ment|message|email)",
    r"\b(?:request|enquiry|message|case|ticket)\b[^.]{0,25} (?:logged|created|passed|forwarded|assigned|escalated)\b",
    r"\b(?:is|are) (?:scheduled|due|queued|marked) (?:for|to be) (?:removal|deletion|erasure|suppression|removed|deleted|erased|suppressed)",
    r"\b(?:dealing with|working on|processing) your request\b", r"\bwe have (?:\d+ days|one (?:calendar )?month) to respond\b",
    r"\b(?:is|are) (?:currently |now )?(?:being (?:processed|reviewed|investigated)|under review)",
    # Restricted data is still held, so this doesn't finish a request to delete it.
    r"\bright (?:to|of) restriction of processing has been completed\b",
)
IDENTITY = _rx(r"\b(?:passport|driving licen[cs]e|photo id|proof of (?:id|identity|address)|utility bill)\b")
ASK = _rx(
    r"\bplease (?:\w+ )?(?:provide|send|supply|complete|fill|confirm|verify|click|reply with|upload|submit|use|attach|visit|tell|let (?:me|us) know (?:which|what|your))\b",
    r"\b(?:we|i)(?:'ll| will| would)? (?:also )?(?:need|require) (?:you|your|a|some|more|further|additional|proof|the)\b",
    r"\byou (?:must|need to|will need to|are required to)\b",
    r"\b(?:until|unless) you (?:\w+ )?(?:provide|send|supply|complete|confirm|verify)\b",
    r"^click \b.*\bto (?:confirm|verify|complete)\b",
    r"\brequests? must be (?:submitted|made|sent)\b",
    r"\b(?:could|can|would) you (?:please )?(?:provide|send|supply|confirm|verify|tell|reply with|reply to this|let (?:me|us) know)\b",
    r"\bplease (?:sign|return)\b", r"\b(?:log|sign) in to your account and\b",
)
# "If your query is about X, please use our form." Only used when the reply says nothing clearer.
REDIRECT = _rx(
    r"\bplease (?:exercise your (?:\w+ )?rights?|(?:submit|make|send) your (?:\w+ )?requests?)\b.*\b(?:via|through|using|on) our\b",
)
# "Please submit your request through our Privacy Center" means that this email won't do, even if they received it.
ELSEWHERE = _rx(r"^(?:to [\w ]{1,60}, )?please (?:submit|make) your (?:\w+ ){0,3}requests? (?:via|through|using|on) our\b")
BLOCKING = _rx(
    r"\bbefore we can\b", r"\b(?:cannot|unable to|not able to)\b.*\b(?:until|unless|without)\b",
    r"\b(?:to|so (?:that )?(?:we|i) can) (?:proceed|continue|process|progress|complete|action|verify)\b",
    r"\b(?:need|require) you to\b", r"\byou (?:must|are required to)\b",
)


class _HTMLText(HTMLParser):
    HIDDEN = {"script", "style", "head", "title", "blockquote", "template"}
    BLOCKS = {"p", "div", "tr", "table", "li", "ul", "ol", "h1", "h2", "h3", "h4", "hr"}
    VOID = {"br", "hr", "img", "meta", "link", "input", "col", "area", "base", "wbr", "source"}

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.parts, self.hidden = [], []

    def handle_starttag(self, tag, attrs):
        if tag == "br":
            self.parts.append("\n")
        elif tag in self.BLOCKS:
            self.parts.append("\n\n")
        if tag in self.VOID:
            return
        attrs = {key: (value or "").lower() for key, value in attrs}
        style = attrs.get("style", "").replace(" ", "")
        concealed = (
            tag in self.HIDDEN or "hidden" in attrs or "display:none" in style
            or "visibility:hidden" in style or "gmail_quote" in attrs.get("class", "")
        )
        if self.hidden or concealed:
            self.hidden.append(tag)

    def handle_endtag(self, tag):
        if tag in self.hidden:
            while self.hidden.pop() != tag:
                pass
        elif tag in self.BLOCKS:
            self.parts.append("\n\n")

    def handle_data(self, data):
        if not self.hidden:
            self.parts.append(re.sub(r"\s+", " ", data))


def html_to_text(markup):
    parser = _HTMLText()
    parser.feed(markup)
    parser.close()
    return "".join(parser.parts)


def sentences(text):
    """Normalise a reply, drop the quoted original and split what is left."""
    text = unicodedata.normalize("NFKC", text).replace("\r\n", "\n").replace("’", "'").replace("‘", "'")
    text = "".join(c for c in text if c == "\n" or unicodedata.category(c) not in ("Cf", "Cc", "Cs"))
    lines = [line.strip() for line in text.split("\n")]
    kept = []
    for index, line in enumerate(lines):
        if line.startswith(">"):
            continue
        rest = " ".join(lines[index:index + 3])
        if re.match(r"On .{5,200}\bwrote:", rest):
            following = [item for item in lines[index + 1:index + 6] if item]
            if any(item.startswith(">") for item in following):
                kept.append("")
                continue
            break
        if re.match(r"-{2,} ?(?:original|forwarded) message", line, re.I) or line == "_" * len(line) and len(line) > 9:
            break
        if re.match(r"\*?From:", line) and re.search(r"\b(?:Sent|Date|To|Subject):", " ".join(lines[index + 1:index + 5])):
            break
        kept.append("\n" + line if re.match(r"[-*•] ", line) else line)
    result = []
    for block in re.split(r"\n\s*\n|\n(?=[-*•] )", "\n".join(kept)):
        block = re.sub(r"\s+", " ", block).strip()
        result.extend(part for part in re.split(r"(?<=[.!?;]) +(?=\S)", block) if part)
    return result


def _expand(sentence):
    sentence = re.sub(r"\bcan't\b", "cannot", sentence, flags=re.I)
    sentence = re.sub(r"\bwon't\b", "will not", sentence, flags=re.I)
    return re.sub(r"n't\b", " not", sentence, flags=re.I)


def suggest(text, company=""):
    """Return {outcome, quote, asks_details}, or None when no outcome is clear."""
    if len(text) > MAX_TEXT:
        return None
    found, asks, blocking, redirects, again, unfinished, optional = {}, [], [], [], [], False, False
    for original in sentences(text):
        sentence = _expand(original)
        completed = _completed(_own_name(sentence, company))
        if completed:
            found.setdefault(completed, original)
            continue
        if RIGHTS.search(sentence) or AFTERCARE.search(sentence) or FOOTER.search(sentence) and not ABOUT_YOU.search(sentence):
            continue
        if OPTIONAL.search(sentence):
            optional = True
            continue
        if SEARCH_AGAIN.search(sentence) and not IDENTITY.search(sentence):
            again.append(original)
            continue
        if REFUSED.search(sentence) and not CONDITIONAL.search(sentence):
            found.setdefault("refused", original)
        elif MENTIONS_COMPLETION.search(sentence) and not SUPPRESSION_COPY.search(sentence):
            found.setdefault("partial", original)
        if UNFINISHED.search(sentence) and not SUPPRESSION_COPY.search(sentence):
            unfinished = True
        if PROMISE.search(sentence) and not re.search(r"\b(?:any|if)\b.*\b(?:question|quer)", sentence, re.I):
            found.setdefault("promise", original)
        if RECEIPT.search(sentence):
            found.setdefault("receipt", original)
        if REDIRECT.search(sentence):
            redirects.append(original)
        if ELSEWHERE.search(sentence) and not CONDITIONAL.search(sentence):
            asks.append(original)
            blocking.append(original)
        if ASK.search(sentence) and not re.match(r"if\b", sentence, re.I):
            asks.append(original)
            if BLOCKING.search(sentence) or IDENTITY.search(sentence):
                blocking.append(original)

    def result(outcome):
        quote = blocking[0] if blocking and outcome == "action_needed" else asks[0] if outcome == "action_needed" else found[outcome]
        return {"outcome": outcome, "quote": quote[:MAX_QUOTE], "asks_details": bool(asks) or optional}

    done = [outcome for outcome in ("deleted", "suppressed", "no_data") if outcome in found]
    if again and done == ["no_data"]:
        optional = True
    else:
        asks += again
    if "refused" in found:
        return None if done or asks or "partial" in found else result("refused")
    if done:
        if asks:
            return result("action_needed") if done == ["no_data"] else None
        if "promise" in found or "partial" in found or unfinished and done != ["suppressed"]:
            return None
        return result(done[0])
    if blocking:
        return result("action_needed")
    if "promise" in found or "receipt" in found:
        # "We have received your email" is clearer than a promise such as "We'll delete your profile".
        found["acknowledged"] = found.get("receipt") or found["promise"]
        return result("acknowledged")
    asks = asks or redirects
    return result("action_needed") if asks else None


def parse_structure(raw):
    """Parse an IMAP BODYSTRUCTURE value into nested lists and strings."""
    tokens = re.findall(rb'\(|\)|"(?:[^"\\]|\\.)*"|[^\s()"]+', raw)
    stack = [[]]
    for token in tokens:
        if token == b"(":
            stack.append([])
            if len(stack) > 30:
                raise ValueError("Message structure is nested too deeply.")
        elif token == b")":
            if len(stack) == 1:
                break
            done = stack.pop()
            stack[-1].append(done)
        else:
            text = token.decode("ascii", "replace")
            stack[-1].append(re.sub(r"\\(.)", r"\1", text[1:-1]) if text.startswith('"') else text)
    return stack[0][0]


def text_parts(structure, prefix=""):
    """Yield (section, subtype, charset, encoding, size) for inline text parts only."""
    if isinstance(structure[0], list):
        for number, child in enumerate((item for item in structure if isinstance(item, list) and item), 1):
            if isinstance(child[0], list) or len(child) >= 7:
                yield from text_parts(child, f"{prefix}{number}.")
        return
    kind, subtype = structure[0].lower(), str(structure[1]).lower()
    attachment = any(
        isinstance(item, list) and item and str(item[0]).lower() == "attachment" for item in structure[7:]
    )
    if kind != "text" or subtype not in ("plain", "html") or attachment:
        return
    params = structure[2] if isinstance(structure[2], list) else []
    names = {str(params[i]).lower(): params[i + 1] for i in range(0, len(params) - 1, 2)}
    yield prefix[:-1] or "1", subtype, str(names.get("charset", "utf-8")), str(structure[5]).lower(), int(structure[6])


def decode_part(raw, subtype, charset, encoding):
    try:
        if encoding == "base64":
            raw = base64.b64decode(raw)
        elif encoding == "quoted-printable":
            raw = quopri.decodestring(raw)
        text = raw.decode(charset, "replace")
    except LookupError:
        text = raw.decode("utf-8", "replace")
    except binascii.Error as error:
        raise ValueError("Invalid base64 text.") from error
    return html_to_text(text) if subtype == "html" else text
