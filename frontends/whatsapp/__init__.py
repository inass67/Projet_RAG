"""Client WhatsApp de MaintiDoc (étiquette 7) : messages, photos, notes vocales, validation des tickets et APPEL vocal.

    cloud_api.py   API WhatsApp Business Cloud de Meta (envoi, médias, signalisation des appels, signature des webhooks)
    assistant.py   conversation : liaison du compte, questions, photos, notes vocales, approbation des tickets
    speech.py      parole -> texte et texte -> parole, 100 % en local (sherpa-onnx)
    calls.py       appel vocal WebRTC (aiortc) : écoute, transcription, réponse parlée
    server.py      webhook FastAPI + simulateur local (démonstration sans compte Meta)
"""
