"""An invented harbour town: books, recordings and documents, and questions about them. Nobody and nothing here is real.

`parts_missing` is how many parts of a question nothing here answers.
"""
BOOKS = {
    "Keeping the Orran Light": {
        1: "The Orran Light was first lit on 4 March 1843. It was paid for by a tax of two pence on each barrel of herring landed at the pier. The tower is 31 metres high and built of grey stone that was carried over the bay by raft. For the first nine years the lamp burned whale oil, which smoked so much that the glass had to be wiped every two hours. In 1852 it was changed to rapeseed oil, which was dearer but burned clean, and the keeper could then sleep for four hours at a time.",
        2: "In fog the lamp cannot be seen from beyond half a mile, so a bell was hung on the seaward side in 1851. It was rung by hand, three strokes and a pause, for as long as the fog lasted. The longest spell was fifty-one hours in November 1860, shared by the keeper, his wife and their two daughters. A clockwork striker replaced the hand in 1874. It had to be wound every six hours, and it froze in hard winters, so the rope was never taken down.",
        3: "There were eleven keepers in all. The last was Mira Tolland, who served from 1931 until the light was made automatic in 1968. She kept a weather book in which she wrote the wind, the sea and the birds she saw each morning. When the light became automatic she asked to stay in the cottage, and the board agreed for a rent of one shilling a year. Her weather book is kept in the town museum and has 13,600 entries.",
        4: "The light turns once in twelve seconds and shows two white flashes. Sailors tell it from the Senna Light in the north, which shows one red flash every five seconds. The turning gear floats in a trough of mercury, so that a child can push the four-ton lens with one finger. The mercury is strained through cloth once a year. Keepers were told to open the windows while they did this, because the vapour is a poison.",
    },
    "Tides and Moorings": {
        1: "The tide in the bay turns about every six hours and a quarter, so there are two high waters in most days. A spring tide comes a day or two after a new or a full moon and rises 5.8 metres here; a neap tide rises only 2.9 metres. Boats that draw more than two metres must not cross the sand bar within ninety minutes of low water at springs. The bar moves a little each winter, and the harbour office measures it again every April.",
        2: "To moor a boat for the night, use four lines: a bow line, a stern line and two springs. The springs run from the bow aft and from the stern forward, and stop the boat from surging along the quay. Leave slack for the fall of the tide, about three times the height it will drop. A boat tied short at high water will hang from its lines at low water, and this is how most boats in the inner harbour were lost before 1900.",
        3: "A bowline makes a loop that does not slip and can be untied after a heavy load. A clove hitch is quick to tie on a post but can work loose when the pull changes direction, so it is finished with two half hitches. Nylon rope stretches by up to a third and is good for anchoring, because it takes up the shock of the waves. Polyester stretches little and is used for the lines that hold sails.",
        4: "The outer mooring buoys are for boats of up to twelve metres and must not be used when the wind is above force six from the east. The chain of each buoy is lifted and looked at every second year. A link that has lost a fifth of its thickness is replaced. Visitors pay eight crowns a night, and the fee is halved from October to March, when the harbour launch does not run.",
    },
    "The Herring Years": {
        1: "At its height in 1907 the town landed 92,000 barrels of herring, and 340 boats worked from the harbour. The fish were gutted and salted on the quay by crews of three women, two to gut and one to pack. A good crew filled thirty barrels in a day and was paid by the barrel. The salt came from Portugal in ships that went home with coal.",
        2: "The herring left the bay within eight years. Catches fell from 92,000 barrels in 1907 to 11,000 in 1915. At the time people blamed the new steam drifters, which could stay out for days. Later studies of old water readings point to warmer water as well: the bay was about one degree warmer in 1914 than in 1905, and the small crustaceans that herring eat moved north. Both causes probably worked together.",
        3: "When the herring had gone, a third of the town left within ten years. The salt sheds stood empty until 1922, when a cooperative of forty families bought six of them for a cannery. The cannery packed mackerel and, from 1930, crab. It gave work to 120 people and closed in 1971. Two of the sheds are now the market hall, and one is a boatbuilding school.",
        4: "A drifter shot its nets at dusk, because herring rise to feed at night. The nets hung like a curtain two miles long, and the boat lay to them until dawn. A steam drifter cost seven times as much as a sailing one and needed four tons of coal a day, so the owners had to fish in all weathers to pay their debts. This is why so many were lost in the storms of 1911.",
    },
    "Building the Clinker Boat": {
        1: "A clinker hull is made of overlapping planks fastened to each other with copper nails, and the frames are bent in afterwards. Larch is best for the planks because its resin keeps out rot. Oak is used for the keel and the frames. A plank must be steamed for one hour for each inch of its thickness and bent into place within half a minute of leaving the steam box.",
        2: "The nails are riveted over a small copper washer called a rove. Work with a partner: one holds a heavy iron against the head of the nail while the other cuts the point and hammers it round over the rove. Never use iron nails with oak that will stand in salt water. The acid in the oak eats them, and the plank turns black and soft around each one within a few years.",
        3: "A new boat leaks for its first days in the water. The planks swell and close the seams, usually within three days. If it still leaks after a week, look first at the garboard, the plank next to the keel, where the bend is hardest and splits are common. Do not fill the laps with hard putty. It cannot move with the planks, and the swelling will tear the nails.",
        4: "A boat of five metres takes a careful amateur about 600 hours and needs nine larch boards of seven metres. The most common mistake is to hurry the first three planks. Every later plank follows their line, and an error of one centimetre at the garboard is four at the top. Check the shape from ahead and from astern after each pair.",
    },
}
RECORDINGS = {
    "Harbour board, October": [
        "Ana: The pier repair will cost forty-two thousand crowns, and we have thirty thousand put aside.",
        "Bo: Then we take the other twelve thousand from the winter fund. The county gives nothing before spring.",
        "Ana: Agreed. The work starts on the second of March, and the ferry uses the north quay for five weeks.",
        "Bo: Lise writes to the ferry company this week. I ask two more builders for a price on the railings."],
    "Museum evening planning": [
        "Lise: We want forty chairs in the market hall and the weather book of Mira Tolland on the table at the front.",
        "Tom: The museum lends it for one evening only, and somebody has to stand beside it the whole time.",
        "Lise: I will do that. The talk is on the fourteenth of November at seven, and tea is free."],
}
DOCUMENTS = {
    "Market hall rules": ["The market hall may be hired until ten in the evening. Chairs are included up to sixty. The hall costs 300 crowns an evening, and half of that for societies of the town.",
                          "Candles and other open flames are not allowed in the hall, because the roof beams are of old larch. The person who hires the hall locks it and brings the key back before nine the next morning."],
    "Launch engine notes": ["Change the oil of the harbour launch after every 100 hours. The engine takes 4.5 litres. The filter is changed every second time.",
                            "If the launch does not start, look at the fuel tap first: it is closed every evening. Then look at the battery, which should show at least 12.4 volts."],
}
QUESTIONS = [
    ("When was the Orran Light first lit, and who paid for it?", 0),
    ("Why was a bell added to the Orran Light, and how was it rung before 1874?", 0),
    ("How do sailors tell the Orran Light from the Senna Light?", 0),
    ("Who was Mira Tolland and what is in her weather book?", 0),
    ("Why did the herring leave the bay?", 0),
    ("What happened to the salt sheds after the herring had gone?", 0),
    ("How do I moor a boat for the night so that it does not hang from its lines at low water?", 0),
    ("What is the difference between a bowline and a clove hitch, and which rope is best for anchoring?", 0),
    ("When may a boat that draws more than two metres cross the sand bar?", 0),
    ("What does a night on a mooring buoy cost in winter?", 0),
    ("Why must iron nails not be used with oak in a boat, and what is used instead?", 0),
    ("My new clinker boat leaks after a week. Where do I look first, and what should I not do?", 0),
    ("How long does it take to build a boat of five metres, and how much larch does it need?", 0),
    ("What will the pier repair cost, where does the money come from, and when does it start?", 0),
    ("What is planned for the museum evening, and may we use candles in the market hall?", 0),
    ("What do I look at when the harbour launch does not start?", 0),
    ("How many keepers did the Orran Light have, and what was each of them paid?", 1),
    ("How tall is the tower of the Orran Light, and how many visitors does it have in a year?", 1),
    ("Compare a steam drifter with a sailing drifter: cost, coal, and how many crew each had.", 1),
    ("What is the population of the town today?", 1),
    ("Who won the rowing race in 1955, and how long is the course?", 2),
    ("What does the hall cost for a society of the town, until when can it be hired, and is there parking?", 1),
    # Of one book, and of what only its records know.
    ("What does Keeping the Orran Light say about the bell?", 0),
    ("What does The Herring Years say about larch?", 0),
    ("What does Tides and Moorings say about anchoring and about nylon rope?", 0),
    ("What do my books say about rot?", 0),
    ("What are the chapters of Keeping the Orran Light?", 0),
    ("Books by Bo Mist", 0),
    ("Do I have a book on zorbleflux?", 0),
]
