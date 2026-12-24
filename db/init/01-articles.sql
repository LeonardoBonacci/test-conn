-- Runs once, when the Postgres container initialises an empty data volume.

CREATE TABLE articles (
    id           bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    source       text        NOT NULL,
    title        text        NOT NULL,
    body         text        NOT NULL,
    published_at timestamptz NOT NULL DEFAULT now()
);

CREATE INDEX articles_published_at_idx ON articles (published_at);

-- One row per generated news reading; article_ids records which articles were merged into it.
CREATE TABLE news_reports (
    id          bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    created_at  timestamptz NOT NULL DEFAULT now(),
    model       text        NOT NULL,
    article_ids bigint[]    NOT NULL,
    analysis    jsonb,
    script      text        NOT NULL
);

CREATE INDEX news_reports_created_at_idx ON news_reports (created_at);

-- Fictional sample articles. Several deliberately overlap (and disagree) so the merge step has
-- something to reconcile: the Teller river flood (1, 2, 3, 9), the Eastline tram (4, 10) and the
-- Lumenix factory (5, 6), which is itself linked to the tram.
INSERT INTO articles (source, title, body, published_at) VALUES
(
    'Valley Courier',
    'Levee breach forces 1,200 from homes in Marrowvale',
    'Around 1,200 residents of Marrowvale were evacuated overnight after a section of the levee near Orrin Bridge gave way under pressure from the swollen River Teller. The town recorded 140 millimetres of rain in 24 hours, the heaviest downpour since records began in 1962. Emergency crews used boats to reach families on the low-lying eastern side of town, and the community hall and two schools have been converted into shelters. Mayor Ines Barrow said the levee had been flagged for repairs in 2023 but funding was repeatedly deferred. "We were told it would hold for another five years," she said. Two people were treated in hospital for mild hypothermia. Officials expect residents to be away from their homes for at least a week.',
    now() - interval '30 hours'
),
(
    'National Wire',
    'Hundreds evacuated as dam release floods river town',
    'Roughly 800 people have left their homes in the river town of Marrowvale after operators of the upstream Kessick Dam carried out an emergency water release to protect the structure. A spokesperson for the regional water authority confirmed the release but said it was "a necessary and controlled measure" after 140 millimetres of rain fell across the catchment in a single day. The authority made no mention of any levee failure. No injuries have been reported. Local business owners criticised the lack of warning, saying they received text alerts less than an hour before the water reached the main street. The regional government has promised an independent review of how the dam release was communicated.',
    now() - interval '26 hours'
),
(
    'Meteorological Office',
    'More rain on the way for the Teller valley',
    'Forecasters have issued an amber warning for the Teller valley, with a further 60 to 80 millimetres of rain expected on Thursday. The River Teller is predicted to peak at 6.2 metres at the Marrowvale gauge on Wednesday night, which is 40 centimetres above the level reached during last night''s flooding. Conditions should ease from Friday, with a dry and mild weekend expected across most of the region. Residents in flood-prone areas are advised to keep emergency kits ready and to follow guidance from local authorities. The office noted that this autumn is already the wettest in the valley for more than sixty years.',
    now() - interval '20 hours'
),
(
    'Halvert Herald',
    'Council approves Eastline tram after marathon debate',
    'Halvert city council has voted seven to four to approve the Eastline tram, a nine-kilometre route connecting the city centre with the Northgate industrial park and the eastern suburbs. The project is budgeted at 410 million euros, with construction due to begin next spring and the first trams running in 2029. Supporters argued the line would cut commuting times by half and attract new employers to Northgate. Opponents raised concerns about years of roadworks on the busy Corran Road and questioned whether passenger forecasts were realistic. Councillor Theo Marsh, who voted against, called the business case "optimistic at best". The council will now seek a construction partner through an open tender.',
    now() - interval '48 hours'
),
(
    'Tech Today',
    'Lumenix picks Halvert for new chip factory, 900 jobs promised',
    'Semiconductor firm Lumenix has confirmed it will build its first European factory at the Northgate industrial park in Halvert, creating 900 jobs. Chief executive Dana Okafor said the decision was "sealed" by the city''s approval of the Eastline tram, which will give workers a direct link to the site. Production of power-management chips for electric vehicles is scheduled to begin in 2027. The company is investing 1.2 billion euros in the plant and plans a training partnership with Halvert University to supply technicians and engineers. Okafor said the region''s renewable energy supply was another deciding factor.',
    now() - interval '40 hours'
),
(
    'Business Daily',
    'Lumenix plant: 650 permanent roles, analysts urge caution',
    'Lumenix''s planned Halvert factory will employ 650 permanent staff once fully operational, according to planning documents filed with the city, alongside up to 1,500 temporary construction jobs. The filings put the start of production in early 2028, a year later than the company''s public announcement. Analysts at Morrow Capital noted that the chip market is cyclical and that two similar projects elsewhere in Europe were delayed last year. "The headline numbers tend to shrink," said analyst Priya Lund. The investment figure of 1.2 billion euros matches the company''s own statement. Lumenix declined to comment on the difference in job numbers.',
    now() - interval '36 hours'
),
(
    'Sports Desk',
    'Harriers win Regional Cup in late drama',
    'Halvert Harriers lifted the Regional Cup for the first time in eleven years after a 2-1 victory over Port Selby at a sold-out Halvert Stadium. Port Selby took the lead through a first-half header, but substitute Milo Grant equalised on the hour and then struck the winner in the 89th minute with a curling shot from the edge of the area. Manager Ruth Calder praised her side''s resilience, saying they "never stopped believing". The club will hold an open-top bus parade through the city centre on Saturday. Grant, just nineteen, has now scored in each of his last four appearances.',
    now() - interval '14 hours'
),
(
    'Science Weekly',
    'Glowing squid species discovered off the Selby Trench',
    'Marine biologists from Halvert University have identified a previously unknown species of bioluminescent squid at a depth of 2,300 metres in the Selby Trench. The animal, roughly the length of a pencil, produces flashes of blue light in rapid patterns that the researchers believe may be used to communicate with others of its kind. The team captured footage using a remotely operated submarine during a three-week expedition. Lead researcher Dr. Amara Voss said the find shows "how little we still know about our own coastal waters". The species has been provisionally named Lucidoteuthis selbyensis, and a paper describing it will be published next month.',
    now() - interval '60 hours'
),
(
    'Health Bulletin',
    'Hospital waiting times fall, but flooding closes Marrowvale clinic',
    'Average waiting times for planned surgery at hospitals in the region fell by 12 percent over the past quarter, the health board reported, crediting extra weekend operating sessions and a new booking system. However, the board confirmed the Marrowvale community clinic has closed temporarily after floodwater entered the building. Patients are being redirected to Halvert General Hospital, and a mobile clinic will operate from the Marrowvale community hall, which is also serving as an evacuation shelter. The board said around 1,000 residents had been displaced by the flooding and urged anyone needing regular medication to contact their pharmacy.',
    now() - interval '18 hours'
),
(
    'Halvert Herald',
    'Treasurer defends rising cost of Eastline tram',
    'City treasurer Lena Ruiz has defended the cost of the Eastline tram after opposition councillors pointed out that last year''s budget estimated the project at 380 million euros, compared with the 410 million euros approved this week. Ruiz said the increase reflected higher steel and construction prices and the addition of a new stop serving the Northgate industrial park, requested after talks with prospective employers. She insisted the city would not raise local taxes to pay for the line, with funding split between the national transport fund and city borrowing. Councillor Theo Marsh said residents deserved "a straight answer on what this will really cost".',
    now() - interval '10 hours'
);
