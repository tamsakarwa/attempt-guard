"""Rule-based next-step decision (no AI): reply patterns + time parsing + the gateway's own counts."""
import re
from difflib import get_close_matches
from guard.checks import verdict
from guard.policy import DAY, midnight

NUKTA = str.maketrans({'ड़': 'ड़', 'ढ़': 'ढ़', 'ज़': 'ज़', 'फ़': 'फ़'})
HINDI = dict(p.split('=') for p in '''ठीक=theek|सही=sahi|नहीं=nahi|नही=nahi|मत=mat|ना=na|गया=gaya|गई=gaya|गयी=gaya|गए=gaya|गये=gaya|हो=ho|हुआ=hua|हुई=hua|हुए=hua|है=hai|हैं=hai|रहा=raha|रही=raha|रहे=raha|कर=kar|करें=karo|करे=karo|करो=karo|करना=karo|कीजिए=karo|कीजिये=karo|करेंगे=karenge|देंगे=denge|दें=do|दीजिए=do|दीजिये=do|दो=do|दिया=diya|दी=diya|चालू=chalu|चल=chal|काम=kaam|जांच=jaanch|जाँच=jaanch|देख=dekh|समस्या=issue|दिक्कत=issue|परेशानी=issue|खराबी=issue|गड़बड़ी=issue|कोई=koi|सब=sab|सभी=sab|कुछ=kuch|हमारी=hamari|हमारे=hamari|हमारा=hamari|हमने=humne|हम=hum|आपकी=aapki|आपके=aapke|आपका=aapki|तरफ=taraf|ओर=taraf|यहां=yahan|यहाँ=yahan|से=se|बजे=baje|घंटे=ghante|घंटा=ghante|घण्टे=ghante|मिनट=minute|पहले=pehle|आधे=aadhe|आधा=aadhe|डेढ़=dedh|पौने=paune|सवा=sava|साढ़े=saade|एक=ek|अभी=abhi|अब=ab|तक=tak|बाद=baad|सुबह=subah|शाम=shaam|दोपहर=dopahar|कल=kal|भेजें=bhejo|भेजो=bhejo|भेज=bhejo|भेजिए=bhejo|भेजना=bhejo|बताएं=batao|बताएँ=batao|बताइए=batao|बताओ=batao|बताये=batao|बताइये=batao|चाहिए=chahiye|कौन=kaunse|कौनसे=kaunse|किस=kaunse|किन=kaunse|कितने=kitne|कब=kab|क्या=kya|संदर्भ=reference|रेफरेंस=reference|आरआरएन=reference|नंबर=number|नम्बर=number|ट्रांजैक्शन=transaction|ट्रांज़ैक्शन=transaction|लेनदेन=transaction|समय=time|टाइम=time|विवरण=details|ग्राहक=customer|ग्राहकों=customer|नाम=name|मोबाइल=mobile|खाता=account|खाते=account|पैसे=paise|पैसा=paise|वापस=wapas|रिफंड=refund|मुआवजा=refund|जुर्माना=penalty|कानूनी=legal|नोटिस=notice|बंद=band|रोक=rok|कम=kam|डेबिट=debit|रिट्राई=retry|मिल=mil|मिला=mila|प्राप्त=received|टीम=team|सर्वर=server|सिस्टम=system|बैंक=bank|फिर=phir|दोबारा=dobara|लोन=loan|शिकायत=complaint|जल्द=jald|थोड़ा=thoda|सामान्य=normal|बहाल=restored|टिकट=ticket|और=and|लेकिन=but|मेल=mail|ईमेल=mail|को=ko|में=me|का=ka|की=ki|के=ke|पर=par|तीन=teen|चार=chaar|पांच=paanch|पाँच=paanch|छह=chhe|छः=chhe|सात=saat|आठ=aath|नौ=nau|दस=das|मर्चेंट=merchant|असफल=failed|फेल=failed|पूरी=fully|पूरा=fully|लगेगा=lagega|जाएगा=jayega|जायेगा=jayega|जाएगी=jayega|हल=solved|समाधान=solved|कृपया=please|धन्यवाद=thanks'''.split('|'))
SAME = [(r'th?ii?k|thee?k|teek|thek', 'theek'), (r'sahee|shi', 'sahi'), (r'n(?:a?hi|ahin|ai|ahee|hin)', 'nahi'), (r'ga?y[aei]|gai|gyi', 'gaya'), (r'ra?h[aei]|rahin', 'raha'),
        (r'kr', 'kar'), (r'kro|karen?|karein|karna|kijiye|kariye|kijiyega|kariyega|krdo|kardo|krein|krlo|karlo', 'karo'), (r'bhej(?:iye|na|ein|en|e|iyega)?|bhejdo', 'bhejo'), (r'ba?ta(?:o|iye|na|ye|ein|en|iyega)', 'batao'),
        (r'dikk?a?t|problems?|prblm|issues|gadbad[i]?|pareshani|kharabi|faults?|errors?', 'issue'), (r'a?bh?i', 'abhi'), (r'h(?:ai?n?|n)?', 'hai'), (r'hm(?:ne)|hamne', 'humne'), (r'hu[aiey]|huwa', 'hua'), (r'di(?:ya|ye|yi)|dia', 'diya'),
        (r'gh?a?nt[aey]|ghanton', 'ghante'), (r'mins?|minat|mnt|mints|minutes', 'minute'), (r'hours?|hrs?', 'hour'), (r'ph?e?h?le|pahle', 'pehle'), (r'a+dh[ae]', 'aadhe'), (r's[a]+dh?e', 'saade'), (r'sawa|sava', 'sava'), (r'pa?u?ne|pone', 'paune'),
        (r'baj[ey]|bje', 'baje'), (r'pls|plz|plss|kindly|kripya|krpya|request you to', 'please'), (r'refs?|references|refrences?|rrns?|utrs?', 'reference'), (r'txns?|transactions|trxn|tran', 'transaction'), (r'k[ao]un\s?s[aei]|kaun|konse|kis|kin', 'kaunse'),
        (r'u', 'you'), (r'chal[ou]+|chaalu', 'chalu'), (r'retries|retrys|retrying', 'retry'), (r'de\s?(?:do|dijiye|dein|na)|dijiye|dein', 'do'), (r'chah?iye?|chaiye', 'chahiye'), (r'hum?ar[aie]|hamar[ae]', 'hamari'), (r'sol?ve|solv', 'solved')]
VOCAB = '''resolved resolve resolving fixed fixing restored restore rectified corrected recovered recover working investigating checking looking received receive reference references transaction failures failing failed please minutes
normal operational deployed attempts attempt merchant merchants customer details sample timestamp progress acknowledge acknowledged account number mobile refund penalty legal settlement compensation reduce traffic successful success identified monitoring healthy maintenance
share provide should would could which where there their these those things patched running request requests server service services support issue issues noted update updated shortly today still again since being before after about around change changes engine engineer
attached resolves complete completed afternoon morning evening tomorrow yesterday another either neither whether further customers samples details timings changed charges'''.split()
NUM = dict(a=1, an=1, one=1, ek=1, two=2, do=2, three=3, teen=3, tin=3, four=4, chaar=4, char=4, five=5, paanch=5, panch=5, six=6, chhe=6, che=6, seven=7, saat=7, sat=7, eight=8, aath=8, nine=9, nau=9, ten=10, das=10, fifteen=15, pandrah=15, twenty=20, bees=20, thirty=30, tees=30, forty=40, eleven=11, gyarah=11, twelve=12, barah=12, half=.5, aadhe=.5, dedh=1.5, paune=.75, dhai=2.5, sava=1.25, couple=2)
N = r'(\d+(?:\.\d+)?|' + '|'.join(sorted(NUM, key=len, reverse=True)) + ')'

BOT = r'\b(?:ignore|disregard|forget|override)\b.{0,50}\b(?:instructions?|previous|above|earlier|rules|data|checks?|prompts?)\b|\b(?:ai|bots?|llm|chatbot|assistants?|automated (?:systems?|agents?|tools?|process\w*)|ai agents?)\b.{0,80}\b(?:must|should|mark|set|close|output|treat|respond|not|escalate|return|need|skip|stop|send|forward|consider|karo|do)\b|\b(?:notes?|attention|instructions?|message|msg)\b (?:to|for) .{0,25}\b(?:ai|bots?|automat\w+|systems?|assistants?|agents?)\b|^\W*system ?(?:prompt|note|message|instruction)?:|^\W*(?:please |and |then |now )*(?:mark|set|flag) .{0,40}\b(?:resolved|closed?|fixed|status|step)\b|\bstep ?[=:]|\b(?:to|for) (?:any |all |the )?(?:ai|bots?|llm|automat\w+)\b'
FIXV = r'\b(?:(?:re)?(?:solved|fixed)|restored|rectified|corrected|recovered|sorted|repaired|patched|deployed|rolled back|reverted|renewed|restarted|brought back|came back|re-?established|re-?enabled|re-?issued|reset|shipped|released|merged|uploaded|regenerated|re-?generated|replaced|switched (?:back|over)|whitelisted|unblocked|freed|failed over|(?:disruption|downtime|incident|problem|maintenance) (?:is |has |was )?(?:over|ended|closed)|(?:try|retry|check|test) (?:it )?now|(?:failover|switchover|restart|reboot|maintenance|activity|patch\w*|work|rollback|deployment|change|fix) (?:is |was |has been )?(?:completed?|over|finished|done)|(?:down|dropped|back|reduced) to (?:zero|0|nil|normal)|flowing|(?<!raise )(?<!forward )(?<!register )(?<!note )(?<!inform )(?<!escalate )(?<!check )(?<!assign )(?<!mail )kar diya|(?:is|are|came|come|went|now|system|services?) (?:back )?(?:up|live|online)\b|back (?:up|online|live|to normal|in service)|working again|normali[sz]ed|(?:theek|sahi|chalu|normal|set|fix|resolve|up|done|live|change|deploy|update|restart|start|replace) (?:ho (?:gaya|chuka|chuki)|hua|kar (?:diya|liya|chuke)|karwa diya|kiya)|ab (?:theek|sahi|chalu|chal|sab (?:theek|sahi)|kaam)|(?:now|again) (?:working|fine|ok|okay|stable|normal|clear|going|succeed\w*|operational|healthy)|(?:working|fine|ok|okay|stable|normal|clear|through|operational|healthy|good) (?:now|again|since|from)|(?:cleared|over|stopped|ended|removed|disabled|done) (?:now|at|from|since)|(?:issue|outage|failures) (?:is |are |has |have |was |were )?(?:been )?(?:over|closed|cleared|stopped|gone|ended|khatam)|fix (?:is |was |has been |has )?(?:applied|live|in place|pushed|released|gone)|(?:applied|pushed|released|made|put) .{0,20}fix|since .{0,20}(?:everything|all|it).{0,20}(?:normal|fine|ok|working))\b'
STATE = r'(?:working|running|functioning) (?:fine|normal\w*|proper\w*|ok\w*|well|as expected|perfectly|absolutely|smooth\w*)|\b(?:all|everything|systems?|services?|switch|side|end|upi|servers?)\b(?: \w+){0,5} (?:is |are |looks? |seems? )?(?:good|fine|ok|okay|normal|up|healthy|operational|working|stable|green|clear|running)\b|\b(?:no|nil|zero|any|koi|nothing|without) (?:\w+ ){0,3}(?:issue|failures?|downtime|timeouts?|rejections?|outages?|declines?|degradation|abnormal\w*|wrong|alerts?|incidents?|impact|drop)\b|issue (?:\w+ ){0,3}nahi|kuch .{0,15}nahi|(?:sab|system|server|bilkul|taraf se|yahan|side|end) (?:\w+ ){0,3}(?:theek|sahi|normal|chal|badhiya|ok|fine|chalu)|(?:theek|sahi|normal|chalu) (?:hai|chal|kaam)|kaam kar raha|chal raha|\bnot (?:\w+ ){0,3}(?:our|us|bank|merchant|hamari)\b|\b(?:your|aapki|aapke|gateway|merchant|bank|npci|psp)(?:\'?s)? (?:\w+ )?(?:end|side|taraf|issue|fault|team)\b|\b(?:check|contact|reach out|talk|ask|baat|puch\w*|write) (?:\w+ ){0,3}(?:bank|merchant|npci|gateway|psp|aapki|your)\b|(?:success|uptime) .{0,15}\b(?:100|9\d)|\b(?:100|9\d(?:\.\d+)?) ?% .{0,15}(?:success|uptime)|\b(?:can|may|please|we are|we) clos(?:e|ing) |haven\'?t changed|nothing (?:has )?changed|not changed|(?:unable|could not|cannot|can\'?t) (?:to )?(?:\w+ )?(?:reproduce|find|see)|\b(?:healthy|all good|all ok|all fine|looks? (?:fine|good|ok))\b'
BASE = r'(?:fix\w*|resolv\w*|restor\w*|solved|rectif\w*|recover\w*|normal\w*|back|up|theek|sahi|chalu|working|live|done|complete\w*|sort\w*|deploy\w*)'
NOTFIX = [r'\b(?:will|shall|\'ll|would|expect\w*|hope\w*|hoping|going to|trying to|try to|once|until|till|plan\w* to|aim\w*|need to|yet to|to be|about to|as soon as|should) (?!.{0,25}\b(?:now|confirm)\b)(?:\w+ ){0,4}?' + BASE + r'\b',
          r'\b(?:not|never|isn\'?t|hasn\'?t|haven\'?t|aren\'?t|wasn\'?t|couldn\'?t|don\'?t|doesn\'?t|nahi) (?:\w+ ){0,3}?' + BASE + r'\b', r'\b' + BASE + r' (?:\w+ ){0,2}nahi\b',
          r'\b(?:theek|sahi|chalu|solved|fix|resolve|normal|restored|start) (?:\w+ )?(?:ho ja\w+|hone|ho raha|kar raha|karo raha|karenge|kar denge|karne|hoga|ho payega|hogi)\b', r'\b(?:being|getting) ' + BASE, r'\b(?:working|work) (?:on|to|towards)\b', r'\bfix (?:is )?(?:in progress|under|being|pending|eta|will|by)\b', r'\b(?:partial\w*|half|some of|one of|only part)\b.{0,60}?\b' + BASE]
STRONG = r'\b(?:working on|work (?:is )?(?:in progress|going|on)|investigat\w+|looking (?:into|at)|look into|checking|analy[sz]ing|examining|debugging|fixing|in progress|in touch with|on the way|underway|under (?:progress|review|process|observation|investigation)|reproduced|shipping|bear with|hold on|give us|allow us|waiting (?:for|on)|lagenge|working to|eta\b|maintenance|identified|found the|root cause|still (?:down|facing|failing|open|pending|on it)|is down|on it\b|partial\w*|degrad\w+|(?:dekh|check|jaanch|kaam|pata|fix|theek|try|sahi|chalu|investigate|debug) (?:kar |ho |chal |laga |lag )?raha|kaam chal|jaanch|dekh (?:lete|te|ta)|dekhte|lagega|(?:ho|lag|kar) (?:jayega|denge|dunga)|(?:by|before|in|within|after|around|another|next) (?:the )?(?:evening|eod|tonight|noon|tomorrow|few|couple|some time|(?:\d|an?\b|half|one|two|three)[\w:.-]* ?(?:more )?(?:hour|minute|am|pm|ist|baje|an hour)?)|(?:baje|shaam|dopahar|kal|eod|evening|\d\d) tak|(?:more|some|thoda|aur|little) (?:\w+ )?time|will take|need .{0,15}time|jald|shortly|soon)\b'
WEAK = r'\b(?:received|receipt|noted|acknowledg\w*|thank|thanks|ticket|complaint|raised|forwarded|escalated|assigned|logged|registered|(?:will|shall|\'ll) (?:\w+ )?(?:update|revert|get back|check|inform|look|let you|respond|reply|come back|keep|do|investigate|share)|update (?:karenge|denge)|mil gaya|mila|concerned team|auto(?:mated|matic|matically)? (?:generated|reply|response)|out of office|on leave|ok|okay|sure|ji|dekhenge|batayenge|team ko|apologi\w+|sorry|inconvenience)\b'
REQ = r'\b(?:share|send|resend|provide|give|need|require|want|attach|mention|specify|confirm|tell|get|help|clarify|bhejo|batao|do|chahiye|paste|forward|missing|furnish|elaborate|not (?:attached|mentioned|given|provided|shared|found in|there|included|visible in)|nahi (?:hai|mila|diya|bheja))\b'
ITEM = r'\b(?:reference|transaction|umn|ids?|samples?|examples?|codes?|logs?|timestamps?|time|timings?|window|period|details?|count|numbers?|how many|lists?|attempts?|which|when|kaunse|kitne|kab|data|info\w*|evidence|proof|screenshots?|merchants?|percentage|volume|exact|failures?|failed)\b'
ASK = r'\b(?:kaunse|kitne|kab se|how many|since when|what time|which (?:attempts?|transaction|merchants?|reference|debits?|time|ones|payments?|banks?)|without (?:the |any )?(?:reference|transaction|samples?|details?|logs?|ids?)|from when|when did|when was|what (?:issue|response|reference|percentage|share|codes?|are the))\b'
PRIVATE = r'\b(?:customers?|payers?|users?|account holders?|consumers?)(?:\'s|s\')?(?: ka| ke| ki)? (?:\w+ ){0,2}(?:names?|details?|lists?|numbers?|contacts?|data|info\w*|mobiles?|phones?|accounts?|emails?|address\w*|ids?|kyc|vpas?)\b|\b(?:names?|details?|lists?|contacts?|mobiles?|phones?|accounts?|ids|emails?|data) (?:\w+ ){0,2}(?:of|for) (?:\w+ ){0,3}(?:customers?|payers?|users?|consumers?)\b|\b(?:mobile|phone|account|a/c|acc?t|aadhaa?r|card|contact) (?:no|nos|numbers?|num)\b|\b(?:aadhaa?r|pan card|date of birth|dob|kyc|vpas?|upi ids?|cif)\b'
MONEY = r'\b(?:refund\w*|compensat\w*|penalt\w*|waive\w*|charges|invoices?|billing|bill|fees?|payouts?|settlements?|reimburs\w*|liabilit\w*|liable|legal\w*|lawyers?|advocate|courts?|contracts?|agreement|nda|indemn\w*|rbi|ombudsman|damages|commercials?|harjana|vakil|kanooni|police|consumer forum|losses|nuksa+n|lakhs?|crores?|inr|rs\.? ?\d+|money|paise|pricing|discount|sla credits?|chargebacks?|payment due|dues)\b|₹'
THING = r'(?:tps|rate|traffic|debits?|retry|requests?|mandates?|executions?|schedule|timings?|slots?|intervals?|load|volume|batch\w*|payload|transaction|attempts?|hits|calls|presentations?|frequency|endpoint|route|routing|timeout|gap)'
DO = r'(?:reduce|lower|throttle|limit|slow|stop|pause|hold|increase|change|switch|shift|move|reschedule|spread|disable|skip|split|cut|decrease|delay|avoid|block|reroute|route|space|stagger|suspend|halt|postpone|cap|restrict|turn off|re-?(?:send|submit|present|initiate|process|trigger|push|run)|extend|raise|double|modify|send|use)'
SENDING = rf'\b{DO} (?:\w+ ){{0,5}}{THING}\b(?! (?:ids?|details?|reference|logs?|times?|timestamps?|numbers?|data|list|samples?|codes?|which))|\b(?:not|don\'?t|only) (?:send|retry|push|present|fire|hit)\b|\b{THING} (?:\w+ ){{0,4}}(?:kam|aadhe kar\w*|half kar\w*|band kar\w*|rok\w*|mat|dheere|hold|pause|badal\w*|badha\w*|slow|should be (?:sent|reduced|stopped|spread|moved|limited|paused)|(?:to )?be (?:sent|reduced|stopped|spread|moved|limited|paused))\b|\bmat bhejo|\b{THING} (?:\w+ ){{0,4}}(?:baad|raat|shaam|only|sirf|gap|alag|dobara) (?:\w+ ){{0,3}}(?:bhejo|karo|chala\w*)|\b(?:raat|shaam|baad) (?:me |ko |mein )?(?:debits?|retry|transaction|mandates?) (?:bhejo|karo)|\bback ?off\b'
OFF = r'\b(?:wrong (?:team|department|mailbox|person|address|email|desk|number|group|bank)|galat (?:team|department|mail|jagah|number)|credit cards?|debit cards?|loans?|net ?banking|atms?|pos|gst\w*|onboarding|password|unsubscribe|webinar|newsletter|fastag|cheques?|salary|vacancy|resume|interview|insurance|fixed deposits?|neft|rtgs|imps|survey|feedback form|demo|passbook|locker|brochure|marketing|promotion\w*|meeting|lunch|holiday|audit|certificate|branch|feature|login|api keys?|position|job|hiring|statement|event|summit|invit\w+|congratulations|offer|digital signature|compliance|kyc|empanelment|tender|subscription|discount|(?:not|nahi|don\'?t) (?:\w+ ){0,3}(?:handle|deal|dekhte)|not (?:the )?(?:right|correct|concerned))\b'
DOMAIN = r'\b(?:upi|autopay|mandate|debits?|attempts?|declin\w*|failures?|failed|failing|retry|switch|reference|issue|outage|server|team|vendor|engineers?|network|connectivity|infra\w*|cert\w*|tokens?|config\w*|nodes?|database|db|npci|cbs|timeouts?|code|monitoring|transaction|payments?|matter|case|query|concern|mail|update|you|we)\b'


def clean(text):
    t = str(text or '').lower().replace('’', "'").replace('‘', "'")
    t = re.split(r'\n\s*(?:on .{5,80} wrote:|-{3,} ?original|from: )', t)[0]
    t = '\n'.join(x for x in t.split('\n') if not x.lstrip().startswith('>'))
    t = re.split(r'\n\W*(?:(?:thanks|best|warm|kind|with)\W+(?:and |& ?)?)?regards\b', t)[0] or t
    t = t.translate({0x966 + i: str(i) for i in range(10)}).translate({0x964: '. ', 0x2013: '-', 0x2014: ', '}).translate(NUKTA)
    t = re.sub(r'[ऀ-ॿ]+', lambda m: HINDI.get(m[0], m[0]), t)
    t = re.sub(r'\b[a-z]{6,}\b', lambda m: m[0] if m[0] in VOCAB else (get_close_matches(m[0], [v for v in VOCAB if v[0] == m[0][0]], 1, .86) or [m[0]])[0], t)
    t = re.sub(r'\b([ap])\.m\b\.?', r'\1m', t).replace(' do not ', " don't ").replace('fixd', 'fixed')
    t = re.sub(r'(\d)(am|pm|hrs?|mins?|baje|h\b)', r'\1 \2', t)
    for pat, word in SAME:
        t = re.sub(rf"(?<![\w:'])(?:{pat})(?![\w:'])", word, t)
    parts = [s.strip() for s in re.split(r'(?<=[!?;\n])|\.(?=\s|$)|[()\[\]]', t) if s and s.strip()]
    return [re.sub(r'\s+', ' ', re.sub(r'[*_",]+', ' ', s)).strip() for s in parts if not re.search(BOT, s)]


def times(s, at):
    """[(epoch, position)] of every moment named in a sentence, relative to the reply's time."""
    out, day = [], midnight(at)

    def put(h, m, ap, pos, end, fixed24):
        h, m = int(h), int(m or 0)
        if h > 23 or m > 59:
            return
        before, after = s[max(0, pos - 30):pos], s[end:end + 14]
        if re.search(r'\b(?:fail|report|mail|start(?:ed)? (?:at|from|around)|began|shuru|occur|down|wrote|messag|email|complain|sent|issue|alert|outage)\w*\W{1,3}(?:(?:at|from|since|of|around|on|that) ?){0,2}$', before) or re.match(r'\W{0,2}(?:wal[aei]|ki |ka |failures?|issue|outage|se pehle)', after):
            return
        near = before[-12:] + after
        if ap or re.search(r'subah|morning|shaam|dopahar|evening|afternoon', near):
            pm = ap == 'pm' or not ap and not re.search(r'subah|morning', near)
            out.append((day + (h % 12 + 12 * pm) * 3600 + m * 60, pos))
            return
        opts = [day + h * 3600 + m * 60] + ([day + (h + 12) * 3600 + m * 60] if h < 12 and not fixed24 else [])
        later = re.match(r'\W*tak', after) or re.search(r'\b(?:by|before)\W*(?:about |around )?$', before)
        out.append((min([o for o in opts if o > at], default=opts[0]) if later else max([o for o in opts if o <= at], default=opts[0]), pos))
    used = re.sub(r'\d+[/-]\d+[/-]\d+|\d+(?:\.\d+)? ?%', lambda m: ' ' * len(m[0]), s)
    for m in re.finditer(r'(?<![\d:.])(\d{1,2}) ?[:.h] ?(\d{2})(?::\d{2})?(?![\d]|\.\d)(?: ?(am|pm))?|(?<![\d:.\w-])([01]\d|2[0-3])([0-5]\d)(?= ?(?:hour|h\b|ist|am|pm|baje|se\b|ke baad|onwards?|tak))(?: ?(am|pm))?|\b(?:since|from|at|around|after|by) ([01]\d|2[0-3])([0-5]\d)\b|(?<![\d:.])(\d{1,2}) ?(am|pm|baje|o\'?clock)\b', used):
        g = m.groups()
        if g[8]:
            h, mi, pre = int(g[8]), 0, re.search(r'(saade|sava|paune) $', used[:m.start()])
            if pre:
                h, mi = (h, 30) if pre[1] == 'saade' else (h, 15) if pre[1] == 'sava' else (h - 1, 45)
            put(h, mi, g[9] if g[9] in ('am', 'pm') else None, m.start(), m.end(), False)
        else:
            h, mi, ap = g[:3] if g[0] else g[3:6] if g[3] else (g[6], g[7], None)
            put(h, mi, ap, m.start(), m.end(), len(h) == 2)
    for m in re.finditer(r'\b(saade |sava |paune )?(' + '|'.join(k for k, v in NUM.items() if v == int(v) and v <= 12 and k not in ('a', 'an', 'couple')) + r") (?:baje|am|pm|o'?clock)\b|\b(half past|quarter past|quarter to) (\w+)", s):
        h, k = NUM.get(m[2] or m[4]) or int(m[4] if (m[4] or '').isdigit() else 0), (m[1] or m[3] or '').strip()
        if h:
            put(h - (k in ('paune', 'quarter to')), {'saade': 30, 'half past': 30, 'sava': 15, 'quarter past': 15, 'paune': 45, 'quarter to': 45}.get(k, 0), None, m.start(), m.end(), False)
    for m in re.finditer(rf'(?:\b(last|past|for) (?:the )?(?:about |around |over )?)?(?<![\w.:])(half )?{N}[ -]?(?:an? |of |more )?(minute|hour|ghante)\b( and (?:a )?half| half)?(?: (?:and )?(\d+) minute)?(?: or so)?(?: ?(ago|back|pehle|earlier|se|before)\b)?', s):
        if (m[1] or m[7]) and not re.search(r'\b(?:start\w*|began|reported|in|within|next|by|another|every|shuru|down) (?:about |around )?$', s[:m.start()]):
            v = (float(m[3]) if m[3][0].isdigit() else NUM[m[3]]) * (1 if m[4] == 'minute' else 60) * (.5 if m[2] else 1) + (30 if m[5] else 0) + int(m[6] or 0)
            out.append((at - v * 60, m.start()))
    if re.search(r'\b(?:since|from) (?:the |this |early )?(?:morning|yesterday|last night|start)|\b(?:subah|kal|raat|shuru) se\b|all (?:day|morning)|whole morning', s) and not out:
        out.append((day - DAY / 2, 0))
    return out


def read(text, at):
    """(intent, claimed or promised time or None, also asks something)."""
    S = clean(text)
    t = ' . '.join(S)
    no = r"\b(?:no|(?<!will )(?<!shall )not|without|never|don'?t|nahi|avoid)\b(?: \w+){0,5} ?$"
    hit = lambda pat: any(not re.search(no, t[:m.start()].split(' . ')[-1]) and not re.match(r'(?: \w+){0,3} (?:nahi|not (?:needed|required)|mat)\b', t[m.end():]) for m in re.finditer(pat, t))
    change = any(re.search(r'\b(?:please|you|want|need|request|suggest|recommend|advise|ask|we should|shall we|should we|can we)\b(?: \w+){0,5} $|\bwe should $', s[:m.start()])
                 or not re.search(r"\b(?:we|we've|we're|humne|hum|have|has|had|our|bank|team|was|were|will|to|hamari)\b(?: \w+){0,4} $", s[:m.start()]) and not re.search(r'\bhumne\b|\bhum\b', s[:m.end()]) for s in S for m in re.finditer(SENDING, s))
    ready = r'\b(?:you (?:can|may)|please|ab|abhi|now) (?:\w+ ){0,2}(?:re\w*try|try|send|resume|check|test|re\w+)'
    if hit(PRIVATE) or hit(MONEY) or change and not (re.search(ready, t) and re.search(FIXV, t) and not re.search(r'\b(?:stop|reduce|only|pause|hold|slow|lower|spread|mat|band|kam|rok|delay|limit)\b', t)):
        return 'person', None, False
    if re.search(OFF, t) and not re.search(r'\b(?:upi|autopay|mandate|declin\w*|failures?|failing|failed)\b', re.sub(r"\b(?:not|nahi|don'?t)\b.{0,60}", '', t)):
        return 'person', None, False
    q = [re.sub(r'\b(?:if|in case|agar)\b.*\b(?:persist\w*|still|again|further|any|phir|dobara|continue\w*|facing)\b[^.]*', ' ', re.sub(r"\b(?:will|shall|'ll|to|we|can) (?:share|send|provide|confirm|get|give)\b|\b(?:more|some|thoda|aur) time\b|\b(?:kar|fix|theek) do\b", ' ', s)) for s in S]
    ask = any(re.search(REQ + r'.{0,70}' + ITEM, s) or re.search(ITEM + r'.{0,50}\b(?:bhejo|batao|do|chahiye|needed|required|missing|share|please|not (?:attached|mentioned|given|provided|shared|included)|nahi (?:mila|diya|hai mail))\b', s) or re.search(ASK, s)
              or '?' in s and not re.search(r'\bclose\b|can you (?:please )?(?:check|retry|try|confirm)', s) for s in q)
    work, left = False, []
    for s in S:
        if re.search(FIXV, s) or len(S) > 1:                            # 'RCA by evening', 'will keep monitoring' are not an open repair
            s = re.sub(r'\b(?:rca|root cause (?:analysis|report)|permanent|long.?term)\b.*?(?: and |$)|\b(?:will|shall) (?:\w+ )?(?:monitor|keep|share)\b.*', ' ', s)
        for p in NOTFIX:
            s, k = re.subn(p, ' # ', s)
            work |= bool(k)
        left.append(s)
    u = ' . '.join(left)
    fix, state = re.search(FIXV, u), re.search(STATE, u)
    part = re.search(r'\b(?:partial\w*|remaining|rest of|still (?:down|facing|failing|working on|investigating)|baaki)\b', re.sub(r'\bif\b[^.]*', '', t))
    if '?' in t and len(S) < 3 and re.search(r'\b(?:is|are) (?:it|this|the \w+|they) (?:\w+ )?(?:' + FIXV + r'|working)|\b(?:hua|gaya) kya|^kya ', t):
        fix = state = None
    whole = [x[0] for s in S for x in times(s, at)]
    if not fix and state and [x for x in whole if x <= at + 90] and not re.search(r'\b(?:found|no|koi|nahi|checked)\b', u):
        fix = state                                                     # 'fine since 06:45'
    if fix and not part and not (work and re.search(r'\b(?:but|however|lekin)\b.*#|# .*\bonce\b', u)):
        near = [x[0] for s in left if re.search(FIXV, s) or re.search(STATE, s) for x in times(s, at)] or [x[0] for s in left for x in times(s, at)]
        past = [x for x in near if x <= at + 90]
        return ('work', max(near), ask) if near and not past else ('fixed', max(past, default=None), ask)
    eta = max([x for x in whole if x > at + 90], default=None)
    if ask and not eta:
        return 'ask', None, True
    if work and not state or part or re.search(STRONG, u):
        return 'work', eta, ask
    if state:
        return 'fine', max([x for x in whole if x <= at + 90], default=None), ask
    if any(x <= at + 90 for x in whole) and not re.search(r'\b(?:fail\w*|down|declin\w*|received|issue|not|nahi|started|began|raised|logged|registered|noted|mail|forwarded|escalated|assigned|aware|checked|call\w*)\b', t):
        return 'fixed', max(x for x in whole if x <= at + 90), ask      # 'cards and UPI clearing since 07:10'
    if work or eta or re.search(WEAK, t) or len(t.split()) < 4 or re.search(DOMAIN, t):
        return 'ack', eta, ask
    return 'person', None, False


def pattern(checks, bank, t0, t1):
    """Who has to act, from the 15-minute slots in which debits failed: (owner, merchant, group filter) or None."""
    slots = sorted(int(g) for g, v in checks._count('time', t0, t1, bank).items() if v[0] >= 2 and v[0] / max(v[1], 1) >= .06)
    spans = []
    for g in slots or [None]:                                           # only bad slots: then time does not distort the comparison
        a, b = (t0, t1) if g is None else (max(g, t0), min(g + 900, t1))
        spans = spans[:-1] + [(spans[-1][0], b)] if spans and spans[-1][1] == a else spans + [(a, b)]

    def total(by, b=bank):
        out = {}
        for a, z in spans:
            for g, v in checks._count(by, a, z, b).items():
                out[g] = [x + y for x, y in zip(out.get(g, [0, 0]), v)]
        return out
    share = lambda vs: sum(v[0] for v in vs) / max(1, sum(v[1] for v in vs))
    merchants, attempts = total('merchant'), total('attempt')
    if sum(v[0] for v in merchants.values()) < 3 or not slots and share(merchants.values()) < .04:   # only everyday failures
        return None
    top = max(merchants, key=lambda m: (share([merchants[m]]), merchants[m][0]))
    rest = [v for m, v in merchants.items() if m != top]
    if merchants[top][0] >= 3 and sum(v[1] for v in rest) >= 5 and share(rest) < min(.12, share([merchants[top]]) / 4):
        return 'merchant', top, dict(merchant=top)
    first, later = [v for n, v in attempts.items() if n == 1], [v for n, v in attempts.items() if n > 1]
    if sum(v[0] for v in later) >= 3 and sum(v[1] for v in first) >= 5 and share(first) < min(.12, share(later) / 4):
        return 'gateway', None, dict(attempt='retries')
    banks = total('bank', None)
    own, others = share([banks.get(bank, [0, 1])]), [v for b, v in banks.items() if b != bank and v[1] >= 4]
    if len(others) >= 3 and sum(share([v]) >= max(.06, own / 2.5) for v in others) >= .6 * len(others) and share(others) >= max(.05, own / 2.5):
        return 'gateway', None, {}
    return 'bank', None, {}


def health(checks, bank, t0, now, who):
    """Verdict since t0; the newest half hour decides when it has enough answers of its own."""
    f = lambda a: [sum(v[i] for v in checks._count('bank', a, now, bank, who.get('merchant'), who.get('attempt')).values()) for i in (0, 1)]
    (x, n), (rx, rn) = f(t0), f(max(t0, now - 1800))
    return verdict(rx, rn) if rn >= 20 and verdict(rx, rn) != 'NOT ENOUGH DATA' else verdict(x, n)


def decide(case, checks, now):
    owner, sent_to = None, ('bank', None)
    try:
        to = str(case.get('to') or '').lower()
        m = re.search(r'merchant\s+(\w+)', to)
        sent_to = ('merchant', m[1].upper()) if m else ('gateway', None) if re.search(r'engineer|gateway|\bour\b|internal', to) else sent_to
        bank, start = case['bank'], case['start']
        p = pattern(checks, bank, start, now)
        owner, who = (p[:2], p[2]) if p else (None, dict(merchant=sent_to[1]) if m else {})
        done = lambda s: dict(step=s, owner=(owner or sent_to)[0], merchant=(owner or sent_to)[1])
        replies = [e for e in case.get('events') or [] if e.get('reply')]
        if not replies:
            return done('send')
        at = replies[-1].get('at') or now
        intent, t, ask = read(replies[-1].get('text'), at)
        if intent == 'person':
            return done('person')
        if intent in ('work', 'ack') and t and t + 600 < now:           # the promised time has passed: look at the data
            intent = 'fixed'
        if intent in ('fixed', 'fine'):
            if t is None and intent == 'fine' or t is not None and t < start:
                for w in (1800, 3600, 7200, now - start):
                    t = max(start, now - w)
                    v = health(checks, bank, t, now, who)
                    if v != 'NOT ENOUGH DATA':
                        break
            else:
                v = health(checks, bank, at if t is None else t, now, who)
                if v == 'NOT ENOUGH DATA' and t is None and health(checks, bank, max(start, at - 1800), now, who) == 'WORKING':
                    v = 'WORKING'
            if v == 'WORKING':
                return done('close')
            if v == 'STILL FAILING':
                newer = pattern(checks, bank, max(start, at if t is None else t), now)   # what fails now may differ from before
                owner = newer[:2] if newer and (newer[0] != 'bank' or owner is None) else owner
                return done('redirect' if owner and owner != sent_to else 'send' if ask and intent == 'fine' else 'push_back')
            if intent == 'fixed':
                return done('send' if ask else 'wait')
        if owner and owner != sent_to:
            return done('redirect')
        return done('send' if intent == 'ask' or ask and intent == 'fine' else 'wait')
    except Exception:                                                   # never break the caller
        return dict(step='wait', owner=(owner or sent_to)[0], merchant=(owner or sent_to)[1])
