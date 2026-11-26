"""Builds a realistic 14-minute podcast transcript (word timings) with known 'truth' regions for testing."""
import random
random.seed(7)
INTRO = ["DISCLAIMER. The views expressed in this podcast are solely those of the speaker and do not constitute advice.",
         "No offence is intended to any religion or community. All rights reserved by Figuring Out Media Private Limited.",
         "Welcome to the show. Today's guest is a well known entrepreneur. Before we begin, please subscribe and hit the bell icon."]
SMALL = ["Yeah so um we were just talking about the weather and stuff.", "It was a long drive honestly and the traffic was crazy basically.",
         "And then we kind of went to this place and it was okay I guess.", "So yeah that is what happened and uh we moved on.",
         "I mean it depends you know like it really depends on the day.", "Right right and then we kind of talked about other things."]
MONEY = ["Why do most people stay broke for their entire life?", "Because they never track where the money goes.",
         "Here's the rule I follow. First, pay yourself 20 percent before anything else.", "Second, automate it so you never decide again.",
         "Third, never touch that account for five years.", "I learned this the hard way when I lost 5 lakh rupees in one bad investment.",
         "That failure changed how I think about money forever."]
FEAR = ["Nobody tells you the truth about starting a business.", "The biggest mistake is waiting until you feel ready.",
        "When I started I was afraid every single day and I cried in my car after the first loss.", "But that fear is the signal that you are growing.",
        "The problem is not fear. The problem is that you let it decide for you."]
OUTRO = ["Thank you for watching this episode.", "Don't forget to like and share and subscribe to the channel.", "Check out my course, link in the description."]
def build():
    words, t, truth = [], 0.0, {}
    def speak(sentences, label=None):
        nonlocal t
        start = t
        for s in sentences:
            toks = s.split()
            for k, w in enumerate(toks):
                d = 0.30 + random.random() * 0.12
                words.append((round(t, 2), round(t + d, 2), w)); t += d
            t += 0.75 + random.random() * 0.3          # pause after a sentence
        if label: truth[label] = (start, t)
    speak(INTRO, "intro")
    for _ in range(14): speak([random.choice(SMALL)])
    for _ in range(6):  speak([random.choice(SMALL), random.choice(SMALL)])
    speak(MONEY, "money")
    for _ in range(18): speak([random.choice(SMALL)])
    speak(FEAR, "fear")
    for _ in range(40): speak([random.choice(SMALL)])
    speak(OUTRO, "outro")
    return words, truth, t
