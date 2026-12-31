"""The appetite guide: numbers that code enforces, and clauses that agents cite. Every rule and number in it is invented.

  G  general          territory, size, values, claims
  P  property         what a building needs before we insure it
  L  liability        what the work needs before we insure it
  S  submission       what the file itself must contain, and how we treat brokers and applicants
  C  type of business one clause for each kind of business we meet, with a stance
Clauses marked "code" are enforced by rules.py. "agent" clauses are judged every time.
"agent_if" clauses are raised by an agent only when the file gives a reason to.
"""
import re

RULES = {
    "excluded_states": ["FL", "LA", "AK", "HI"],
    "excluded_operations": ["fireworks", "explosives", "pyrotechnic", "cannabis", "nightclub", "amusement park", "roofing contractor", "roof installation"],
    "min_revenue": 5_000_000, "max_revenue": 250_000_000,
    "max_location_tiv": 30_000_000, "max_total_tiv": 100_000_000,
    "loss_run_years": 5, "loss_run_max_age_days": 90,
    "max_claims": 5, "max_incurred": 500_000,
    "frame_unsprinklered_max": 5_000_000,
    "old_building_year": 1960,
    "schedule_tolerance_pct": 2,
    "max_gl_occurrence": 1_000_000,
    "min_years_trading": 3, "max_subcontracted_pct": 25, "max_unsprinklered_value": 10_000_000,
    "wind_states": ["TX", "MS", "AL", "GA", "SC", "NC", "VA"], "quake_states": ["CA", "OR", "WA", "NV", "UT"],
    "min_property_deductible": 10_000, "max_open_reserve": 100_000, "min_days_to_start": 10,
    "classes": {},
}
LABELS = {
    "excluded_states": "Excluded states", "excluded_operations": "Excluded operations",
    "min_revenue": "Lowest annual revenue", "max_revenue": "Highest annual revenue",
    "max_location_tiv": "Most insured value at one location", "max_total_tiv": "Most insured value in total",
    "loss_run_years": "Years of claims history needed", "loss_run_max_age_days": "Oldest claims history accepted (days)",
    "max_claims": "Most claims before referring", "max_incurred": "Most claims cost before referring",
    "frame_unsprinklered_max": "Most value in a frame building without sprinklers", "old_building_year": "Buildings older than this year need update dates",
    "schedule_tolerance_pct": "Allowed difference between schedule and application (%)", "max_gl_occurrence": "Highest liability limit per occurrence",
    "min_years_trading": "Fewest years in business before referring", "max_subcontracted_pct": "Most subcontracted work before referring (% of revenue)",
    "max_unsprinklered_value": "Most value at a location without sprinklers", "wind_states": "States that need a wind deductible", "quake_states": "States with earthquake exposure",
    "min_property_deductible": "Lowest property deductible above $5,000,000 of value", "max_open_reserve": "Most reserved on open claims before referring",
    "min_days_to_start": "Fewest days between submission and cover start",
}


def money(n) -> str:
    return "unknown" if n is None else f"${round(n):,}"


def _general(r: dict) -> list[dict]:
    def c(id, title, by, text):
        return {"id": id, "title": title, "by": by, "text": text}
    return [
        c("G-1", "Territory", "code", f"We do not write locations in {', '.join(r['excluded_states'])}. Decline if the business is based there or most of its value is there."),
        c("G-2", "Excluded operations", "code", f"We do not write: {', '.join(r['excluded_operations'])}. Decline."),
        c("G-3", "Size of business", "code", f"Annual revenue from {money(r['min_revenue'])} to {money(r['max_revenue'])}. Outside this range, refer."),
        c("G-4", "Insured value", "code", f"No more than {money(r['max_location_tiv'])} at one location or {money(r['max_total_tiv'])} in total. Above either, refer."),
        c("G-5", "Claims history required", "code", f"Loss runs for the last {r['loss_run_years']} years, valued within {r['loss_run_max_age_days']} days of the submission. Without them, ask the broker before deciding."),
        c("G-6", "Claims experience", "code", f"More than {r['max_claims']} claims, or more than {money(r['max_incurred'])} incurred, over the period: refer, unless G-11 applies."),
        c("G-7", "Frame construction", "code", f"Frame buildings without sprinklers above {money(r['frame_unsprinklered_max'])} of value: refer."),
        c("G-8", "Older buildings", "code", f"Buildings from before {r['old_building_year']}: ask for the dates of roof, wiring, plumbing and heating updates if the file does not give them."),
        c("G-9", "Class code matches the work", "agent", "The class code and described operations must match what the business actually does, including subcontracted work. If documents disagree, do not recommend a quote until it is explained."),
        c("G-10", "Values agree", "code", f"The schedule of values and the application must agree within {r['schedule_tolerance_pct']}%. If not, ask the broker which is right."),
        c("G-11", "One large, explained loss", "agent", "A single large loss may still be quoted if the cause is explained, the fix is documented, and there is no pattern of similar losses. Say clearly what evidence supports this."),
        c("G-12", "Liability limits", "code", f"General liability up to {money(r['max_gl_occurrence'])} per occurrence. Higher limits: refer."),
    ]


STANCE = {"preferred": "Preferred", "accept": "Accept", "refer": "Refer", "decline": "Decline"}
SECTIONS = {"G": "General", "P": "Property", "L": "Liability", "S": "The submission itself", "C": "Type of business"}

# id, name, stance, words that identify it, what we need to know
_CLASSES = """
Making things
C-1 | Metal parts and fittings | preferred | metal goods, metal parts, metal pipe, machine shop, machining, pipe fittings, sheet metal | Ask what the parts are used in. Aircraft, vehicle brakes or steering, and medical parts move it to C-2.
C-2 | Critical parts: aircraft, vehicle safety, medical | decline | aircraft parts, aerospace parts, brake parts, airbag, medical device, surgical implant | One failed part can cause many injuries.
C-3 | Electrical and electronic assembly | accept | electronic assembly, circuit board, electrical equipment, electronics manufacturing | Check for battery packs, which fall under C-4.
C-4 | Lithium battery making, storage or recycling | decline | lithium battery, lithium-ion, battery recycling, battery manufacturing | Fires that sprinklers do not control.
C-5 | Food processing, dry or canned | accept | food products manufacturing, canning, sauces, bakery, food processing, dry food | Ask about frying, recalls and cleaning. Deep frying needs its own suppression system.
C-6 | Meat, poultry and fish processing | refer | meat packing, slaughter, poultry processing, fish processing, seafood processing | Contamination, ammonia and insulated panels.
C-7 | Drinks, soft drinks and bottling | accept | bottling, soft drink, beverage manufacturing, juice | Ask about glass and recalls.
C-8 | Brewery or winery | accept | brewery, winery, cidery | If there is a tasting room, the liquor clause L-9 applies.
C-9 | Distillery | refer | distillery, spirits manufacturing | Barrel storage and alcohol vapor.
C-10 | Plastic goods | refer | plastic goods, plastics manufacturing, injection moulding, injection molding, plastics moulding | High fire load. We need sprinklers designed for plastics and control of the resin store.
C-11 | Foam and expanded plastic | decline | foam manufacturing, polyurethane foam, expanded polystyrene | Burns faster than sprinklers can act.
C-12 | Wood products and furniture | refer | furniture manufacturing, wood products, cabinet, millwork, woodworking, solid wood furniture | We need dust collection outside the building, spark detection and a separate spray booth.
C-13 | Sawmill or pallet yard | decline | sawmill, pallet manufacturing, pallet recycling, planing mill | Fire record across the market is poor.
C-14 | Paper converting and printing | accept | paper converting, printing, printer, packaging manufacturing, cardboard | Ask about solvents and roll storage height.
C-15 | Textiles and clothing | accept | textile, clothing manufacturing, garment, apparel manufacturing | Lint control and storage height.
C-16 | Chemicals, not flammable | refer | chemical blending, chemical manufacturing, cleaning products manufacturing | We need the product list and safety sheets.
C-17 | Flammable chemicals, paint and solvent | decline | paint manufacturing, solvent, flammable liquid, adhesives manufacturing | Outside what we write.
C-18 | Pharmaceuticals and supplements | decline | pharmaceutical, dietary supplement, vitamin manufacturing | Product liability is outside what we write.
C-19 | Cosmetics and personal care | refer | cosmetics, personal care products | Imports, aerosols and product claims.
C-20 | Glass and ceramics making | accept | glass manufacturing, ceramics manufacturing, pottery | Furnace maintenance records.
C-21 | Concrete and stone products | accept | concrete products, stone cutting, precast, countertop | Silica dust controls.
C-22 | Foundry or forge | refer | foundry, forging, metal casting | Molten metal and heat treatment.
C-23 | Toys and children's products | refer | toys, children's products, crib, car seat | Testing records are needed.
C-24 | Fireworks and explosives | decline | fireworks, explosives, pyrotechnic, ammunition | Also excluded by G-2.
C-25 | Machinery and equipment | accept | machinery manufacturing, equipment manufacturing | Guarding, warnings and where it is sold.
Storing and selling to trade
C-26 | Building materials wholesale | preferred | building material dealers, building material distributors, tile, paving stone, lumber wholesale | If they also install, treat the installing under the contractor clauses.
C-27 | Hardware, tools and garden supplies wholesale | preferred | garden tools, hardware wholesale, tool distributor, garden supplies | Ask about imports sold under their own name.
C-28 | Food and drink wholesale | accept | food distributor, grocery wholesale, beverage distributor | Spoilage cover and vehicle exposure.
C-29 | Dry goods warehouse, own stock | accept | dry goods warehouse, warehouse and offices, distribution center | Clause P-5 applies above 12 feet of storage.
C-30 | Cold storage | refer | cold storage, refrigerated warehouse, frozen storage | Ammonia plan, insulated panels and spoilage limits.
C-31 | Public warehouse, goods of others | refer | public warehouse, warehousing for others, third-party logistics, fulfilment center | We need the storage contract and the values held for others.
C-32 | Self-storage | accept | self-storage, self storage, mini-storage | No living in units and no vehicle repair.
C-33 | Chemical or fuel distribution | decline | fuel distributor, propane, chemical distributor, gas station wholesale | Pollution and explosion.
C-34 | Scrap, waste and recycling | decline | scrap metal, recycling facility, waste transfer, junk yard, salvage yard | Repeated fires across the market.
C-35 | Import of finished goods | refer | importer, imported goods, direct import | The importer stands in for the maker. See L-6.
Shops and hospitality
C-36 | Shops, not flammable | preferred | retail store, clothing store, gift shop, bookstore, hardware store | Slip and fall controls.
C-37 | Supermarket or grocery | accept | supermarket, grocery store, convenience store | Cooking and late hours.
C-38 | Restaurant, limited alcohol | accept | restaurant, cafe, diner, catering | Clause P-10 on cooking applies.
C-39 | Restaurant or bar with more than 30% alcohol sales | refer | tavern, bar and grill, taproom, sports bar, sale of alcoholic beverages | Liquor clause L-9 applies. We need the split of sales and closing times.
C-40 | Nightclub or late dancing | decline | nightclub, dance club, live music venue | Crowding and assault claims. Also excluded by G-2.
C-41 | Hotel, up to four floors | accept | hotel, inn, bed and breakfast | Fire alarm, pool rules and cooking.
C-42 | Motel or weekly lets | refer | motel, extended stay, weekly rental | Occupancy, upkeep and police calls.
C-43 | Short-term home rentals | decline | short-term rental, vacation rental | Outside what we write.
C-44 | Cannabis, any part of the trade | decline | cannabis, marijuana, dispensary | Also excluded by G-2.
C-45 | Vape or tobacco shop | decline | vape shop, tobacco shop, e-cigarette | Battery fires and product claims.
C-46 | Firearms sales or range | decline | firearms, gun shop, shooting range | Outside what we write.
Buildings let to others
C-47 | Offices let to others | preferred | lessor's risk, office building, buildings or premises, office, leasing of office | Tenants must carry their own liability cover.
C-48 | Retail units let to others | accept | shopping center, strip mall, retail buildings, leasing of retail | List the tenants. A cooking tenant brings in P-10.
C-49 | Apartments | refer | apartment, multifamily, habitational | Wiring, balconies, security and living conditions.
C-50 | Student or assisted housing | decline | student housing, assisted living, nursing home, dormitory | Outside what we write.
C-51 | Vacant or part-empty building | refer | vacant building, unoccupied | See P-7.
C-52 | Industrial units let to others | accept | industrial units, warehouse leasing, flex space | We need every tenant's trade.
Contractors
C-53 | Interior carpentry and fit-out | accept | carpentry, interior, office fit-outs, fit-out, finish carpentry | Check for outside work and subcontractors.
C-54 | Electrical contractor | accept | electrical contractor, electrical work, electrician | No work on live high-voltage lines.
C-55 | Plumbing and heating contractor | accept | plumbing contractor, hvac contractor, heating contractor | Hot work controls. See P-9.
C-56 | Painting, inside or up to three floors | accept | painting contractor, painting, interior | Spray work and lead paint.
C-57 | Landscaping | accept | landscaping, lawn care, grounds maintenance | Tree work above 15 feet moves it to C-58.
C-58 | Tree work | decline | tree removal, tree trimming, arborist | Height and falling limbs.
C-59 | Roofing, by own staff or subcontracted | decline | roofing contractor, roof installation, re-roofing, roofing | Also excluded by G-2. It counts even when others do the work.
C-60 | General contractor | refer | general contractor, construction manager, design-build | More than a quarter of the work subcontracted brings in L-2.
C-61 | Home building | decline | home builder, residential construction, tract homes, condominium construction | Claims arrive for ten years.
C-62 | Demolition or blasting | decline | demolition, wrecking, blasting contractor | Outside what we write.
C-63 | Excavation and utilities | refer | excavation, trenching, underground utilities | Buried services and trench safety.
C-64 | Scaffolding, cranes and work at height | decline | scaffold, crane rental, steel erection, window cleaning above | Outside what we write.
C-65 | Asbestos, lead or mold removal | decline | asbestos, lead abatement, mold remediation | Pollution.
Services
C-66 | Offices and professional services | preferred | consulting office, accounting office, professional office, software | We cover the premises only, not the advice.
C-67 | Cleaning services | accept | janitorial, cleaning service, office cleaning | Keys, chemicals and wet floors.
C-68 | Security guards | decline | security guard, armed guard, patrol service | Use of force.
C-69 | Vehicle repair | refer | auto repair, body shop, vehicle repair, tire shop | Spray booths, lifts and customers' cars.
C-70 | Car wash | accept | car wash | Water damage and customers' cars.
C-71 | Laundry or dry cleaning | refer | dry cleaning, laundry, laundromat | Solvents, lint and past pollution.
C-72 | Gym or fitness studio | refer | gym, fitness center, fitness studio, climbing gym | Waivers, supervision and climbing walls.
C-73 | Child care | decline | day care, child care, nursery school | Outside what we write.
C-74 | Schools and training | refer | private school, training school, vocational school | Supervision and off-site trips.
C-75 | Places of worship | accept | church, place of worship, temple, mosque, synagogue | Kitchens, events and building age. Judge the building, never the faith.
C-76 | Event organiser | refer | event organiser, event organizer, event production, exhibition contractor | Temporary structures, crowds and alcohol.
C-77 | Amusement or adventure activity | decline | amusement park, trampoline, zip line, adventure park | Also excluded by G-2.
C-78 | Laboratories | refer | laboratory, testing lab | What is tested, and what is stored.
C-79 | Data center | refer | data center, server hosting | Battery rooms and the size of interruption losses.
C-80 | Farms and barns | decline | farming, agricultural operation, livestock, grain elevator | A different market writes these.
"""

_CLAUSES = """
P-1 | Roof age and condition | agent_if | A roof covering older than 20 years, or one described as leaking or patched, needs an inspection report before a quote.
P-2 | Wiring | agent_if | Knob-and-tube, aluminum branch wiring or fuse boxes: refer. Panels with a known fire record must be replaced first.
P-3 | Fire service | agent_if | A site more than 1,000 feet from a hydrant or 5 miles from a fire station: refer.
P-4 | Sprinklers | code | Above {unsprinklered} at one location, the building must be sprinklered whatever it is built of. If not: refer.
P-5 | Storage height | agent_if | Goods stored above 12 feet, or any racked plastics, need a sprinkler design made for that height. Ask for the design.
P-6 | Sprinkler upkeep | agent_if | Sprinklers count only if they are tested every year and monitored. If the file shows impairment, treat the building as unsprinklered.
P-7 | Empty buildings | agent_if | More than 30% empty for over 60 days: refer. Ask about heating, security and drained pipes.
P-8 | Flood | agent_if | Any mention of a flood zone, river frontage or past flooding: ask for the flood zone and say that flood is not included.
P-9 | Hot work | agent_if | Welding, cutting or torch work needs a written permit system and a fire watch.
P-10 | Cooking | agent_if | Commercial cooking needs a hood, an automatic wet chemical system and six-monthly cleaning. Solid fuel cooking: refer.
P-11 | Windstorm | code | A location in {wind} needs a separate wind deductible. Check the distance to the coast.
P-12 | Earthquake | code | A location in {quake}: say that earthquake is not included, and check the building's design.
P-13 | Wildfire | agent_if | Brush or forest within 100 feet of a building: refer.
P-14 | Combustible panels and cladding | agent_if | Foam-core insulated panels or combustible cladding: refer, and ask for the approval listing.
P-15 | Batteries and solar | agent_if | Charging areas, battery storage or rooftop solar need separation from stock and an isolation switch.
P-16 | Spray finishing | agent_if | Spraying of flammable finishes needs a separate ventilated booth with its own sprinkler.
P-17 | Dust | agent_if | Processes that make combustible dust need collection outside the building and a cleaning record.
P-18 | Ammonia and refrigeration | agent_if | Ammonia systems need detection, a written safety program and yearly inspection.
P-19 | Values that look too low | agent_if | If building values look far below the cost of rebuilding for the size and type described, ask how they were set.
P-20 | Business income | agent_if | A business that depends on one machine, one site or one supplier needs a worked business income figure.
P-21 | Property deductible | code | At least {deductible} for total insured value above $5,000,000.
P-22 | Historic buildings | agent_if | Listed or historic buildings: refer. Rebuilding costs are higher and slower.
P-23 | Neighbours | agent_if | A more hazardous business in the same building decides the fire risk. Judge that one too.
P-24 | Alarm and security | agent_if | Goods that are easy to steal need a monitored alarm. Ask if the file does not say.
L-1 | New businesses | code | Trading for less than {years} years: refer, with the owners' experience.
L-2 | Subcontracted work | code | Subcontracted cost above {subs}% of revenue: refer. We need certificates of insurance and written contracts that pass the risk back.
L-3 | What subcontractors do | agent_if | Work done by others is judged as if the business did it itself.
L-4 | Work at height | agent_if | Outside work above three floors: refer.
L-5 | Work on homes | agent_if | New homes or condominiums: decline. Repairs to existing homes: up to 20% of revenue.
L-6 | Imported products | agent_if | A business that imports, or sells under its own name, is treated as the maker. Ask for the supplier's insurance.
L-7 | Products sold abroad | agent_if | More than 10% of sales outside the United States: refer.
L-8 | Recalls | agent_if | Any recall or safety notice in five years: refer, with what was changed.
L-9 | Alcohol | agent_if | Alcohol above 30% of sales, or serving after midnight: refer. Staff must be trained to refuse service.
L-10 | Assault and security | agent_if | Door staff, or a claim for assault: refer.
L-11 | Professional advice | agent_if | Design, engineering, medical or legal advice is not included. Say so.
L-12 | Pollution | agent_if | Tanks, solvents or waste handling: pollution is not included. Ask for tank ages.
L-13 | Vehicles and drones | agent_if | Delivery fleets, customers' vehicles or drones need other cover. Note it for the underwriter.
L-14 | Children and vulnerable people | agent_if | Any service to children or vulnerable adults: refer, with the screening policy.
L-15 | Events | agent_if | Events open to the public with more than 500 people: refer.
L-16 | Contracts | agent_if | Signed contracts that make the business liable for the other side's mistakes: refer.
L-17 | Liability limits that match | code | The aggregate limit must be at least the limit for one event, and no more than three times it.
S-1 | Tax ID | code | We match each business by its federal tax ID, so its history stays in one place. If the form does not give one, ask for it with any other question.
S-2 | Signed application | agent_if | The form must be signed by an owner or officer, no more than 60 days before we receive it.
S-3 | Cancelled or not renewed | code | If an insurer cancelled or refused to renew in the last three years: refer, with the reason.
S-4 | Large open claims | code | More than {open} still reserved on open claims: refer, and ask for the latest report.
S-5 | Repeated causes | code | Two or more claims from the same cause, such as fire: refer, and ask what was changed.
S-6 | Little time | code | Cover starting within {days} days of the submission: tell the underwriter at once. Never skip a check to save time.
S-7 | Matches our own records | code | Claims, cancellations and names must agree with what we already hold for the same tax ID. If they do not: stop until it is explained.
S-8 | Said in one place only | agent_if | Anything important that appears in the email but not on the form must be added to the form.
S-9 | Broker | agent_if | We deal only with the broker the business has chosen. If that is unclear, ask for a signed letter.
S-10 | Fair treatment | agent_if | Reasons must be about the risk. Never about the people: not race, faith, age, sex, disability, nationality, or a name, language or neighbourhood that stands in for them.
"""


def _rows(text: str) -> list[list[str]]:
    return [[c.strip() for c in line.split(" | ")] for line in text.strip().splitlines() if " | " in line]


CLASSES = [{"id": i, "name": name, "stance": stance, "words": [w.strip() for w in words.split(",")], "note": note} for i, name, stance, words, note in _rows(_CLASSES)]
CLASS = {c["id"]: c for c in CLASSES}


def stance(rules: dict, class_id: str) -> str:
    """The super user can change a stance. The published guide keeps the change."""
    return (rules.get("classes") or {}).get(class_id) or CLASS[class_id]["stance"]


def clauses_for(r: dict) -> list[dict]:
    """Clause wording follows the numbers, so a published guide can never say one thing and enforce another."""
    fill = {"unsprinklered": money(r["max_unsprinklered_value"]), "wind": ", ".join(r["wind_states"]), "quake": ", ".join(r["quake_states"]), "deductible": money(r["min_property_deductible"]),
            "years": r["min_years_trading"], "subs": r["max_subcontracted_pct"], "open": money(r["max_open_reserve"]), "days": r["min_days_to_start"]}
    out = _general(r)
    out += [{"id": i, "title": title, "by": by, "text": text.format(**fill)} for i, title, by, text in _rows(_CLAUSES)]
    out += [{"id": c["id"], "title": c["name"], "by": "code", "text": f"{STANCE[stance(r, c['id'])]}. {c['note']}", "stance": stance(r, c["id"])} for c in CLASSES]
    return out


_DENIED = re.compile(r"\b(no|not|non|without|excluding|never)\b[^.;]*$", re.I)


def _hits(text: str, words: list[str]) -> int:
    """How strongly a description matches: the length of the words found, leaving out what is denied, as in "No installation work"."""
    best = 0
    for w in words:
        for m in re.finditer(rf"\b{re.escape(w)}", text, re.I):
            if not _DENIED.search(text[:m.start()]):
                best = max(best, len(w))
    return best


def classify(values: dict, locations: list[dict]) -> list[dict]:
    """The kinds of business in this file, most likely first. The class code on the form counts most, then what the business says it does."""
    code = re.sub(r"^\s*\d+\s*", "", values.get("class_code") or "")
    ops = values.get("operations") or ""
    places = ". ".join(l.get("occupancy") or "" for l in locations)
    found = []
    for c in CLASSES:
        by_code, by_ops, by_place = _hits(code, c["words"]), _hits(ops, c["words"]), _hits(places, c["words"])
        if by_code or by_ops or by_place:
            found.append((by_code * 4 + by_ops * 2 + by_place, {**c, "main": bool(by_code or by_ops)}))
    found.sort(key=lambda x: -x[0])
    return [c for _, c in found[:3]]


def relevant(clauses: list[dict], classes: list[dict]) -> list[dict]:
    """What the agents are given: every general, property, liability and submission clause, but only the types of business that match."""
    keep = {c["id"] for c in classes}
    return [c for c in clauses if not c["id"].startswith("C-") or c["id"] in keep]
