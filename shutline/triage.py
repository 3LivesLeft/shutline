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
RULES = 5  # Raise this when the rules change, so that unclear replies are read again.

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


def suggest(text):
    """Return {outcome, quote, asks_details}, or None when no outcome is clear."""
    if len(text) > MAX_TEXT:
        return None
    found, asks, blocking, redirects, again, unfinished, optional = {}, [], [], [], [], False, False
    for original in sentences(text):
        sentence = _expand(original)
        completed = next((key for key, form in COMPLETED_FORMS.items() if form.fullmatch(sentence)), None)
        if completed:
            found.setdefault(completed, original)
            continue
        if RIGHTS.search(sentence):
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
