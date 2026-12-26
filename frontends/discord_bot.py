"""Client Discord de MaintiDoc (Étape 7) — passe par l'API FastAPI (mêmes contrôles que le web).

Prérequis : pip install discord.py>=2.3 ; variables DISCORD_BOT_TOKEN (secret) et MAINTIDOC_API_URL.
Lancement : python -m frontends.discord_bot   (ou service « discord » de Docker Compose).

Commandes slash :
  /login identifiant mot_de_passe   (réponse visible par vous seul ; le mot de passe n'est pas journalisé)
  /logout
  /ask question [photo]             question, avec photo jointe facultative
Brouillon de ticket : boutons « Approuver ce contenu » / « Rejeter », utilisables UNIQUEMENT par l'auteur de la
demande (l'approbation est liée à l'utilisateur et revérifiée par le serveur MCP).
"""
from __future__ import annotations

import asyncio
import os
from typing import Optional

import discord
from discord import app_commands

from frontends.common import API_URL, ApiClient, format_response, split_text

intents = discord.Intents.default()
bot = discord.Client(intents=intents)
tree = app_commands.CommandTree(bot)
SESSIONS: dict[int, ApiClient] = {}
MAX_LEN = 1900


class ApprovalView(discord.ui.View):
    def __init__(self, owner: int, thread_id: str, content_hash: str) -> None:
        super().__init__(timeout=900)
        self.owner, self.thread_id, self.content_hash = owner, thread_id, content_hash

    async def _decide(self, interaction: discord.Interaction, action: str) -> None:
        if interaction.user.id != self.owner:
            await interaction.response.send_message("Seul l'auteur de la demande peut décider.", ephemeral=True)
            return
        c = SESSIONS.get(self.owner)
        if c is None:
            await interaction.response.send_message("Session expirée : /login", ephemeral=True)
            return
        await interaction.response.defer()
        try:
            resp = await asyncio.to_thread(c.decide, self.thread_id, action, self.content_hash)
        except RuntimeError as exc:
            await interaction.followup.send(f"Erreur : {exc}", ephemeral=True)
            return
        self.stop()
        await interaction.followup.send(format_response(resp)[:MAX_LEN])

    @discord.ui.button(label="Approuver ce contenu", style=discord.ButtonStyle.success, emoji="✅")
    async def approve(self, interaction: discord.Interaction, _: discord.ui.Button) -> None:
        await self._decide(interaction, "approve")

    @discord.ui.button(label="Rejeter", style=discord.ButtonStyle.danger, emoji="🚫")
    async def reject(self, interaction: discord.Interaction, _: discord.ui.Button) -> None:
        await self._decide(interaction, "reject")


@tree.command(name="login", description="Connexion à MaintiDoc")
async def login(interaction: discord.Interaction, identifiant: str, mot_de_passe: str) -> None:
    c = ApiClient(API_URL)
    try:
        data = await asyncio.to_thread(c.login, identifiant, mot_de_passe)
    except RuntimeError as exc:
        await interaction.response.send_message(f"Connexion refusée : {exc}", ephemeral=True)
        return
    SESSIONS[interaction.user.id] = c
    await interaction.response.send_message(f"Connecté : {data['user'].get('name')} ({data['user']['role']}).",
                                            ephemeral=True)


@tree.command(name="logout", description="Déconnexion")
async def logout(interaction: discord.Interaction) -> None:
    c = SESSIONS.pop(interaction.user.id, None)
    if c:
        await asyncio.to_thread(c.logout)
    await interaction.response.send_message("Déconnecté.", ephemeral=True)


@tree.command(name="ask", description="Poser une question (photo facultative)")
async def ask(interaction: discord.Interaction, question: str, photo: Optional[discord.Attachment] = None) -> None:
    c = SESSIONS.get(interaction.user.id)
    if c is None:
        await interaction.response.send_message("Connectez-vous d'abord : /login", ephemeral=True)
        return
    await interaction.response.defer(thinking=True)
    data = await photo.read() if photo is not None else None
    try:
        resp = await asyncio.to_thread(c.ask, question, data)
    except RuntimeError as exc:
        await interaction.followup.send(f"Erreur : {exc}")
        return
    draft = resp.get("proposed_action") if resp["status"] == "awaiting_approval" else None
    view = ApprovalView(interaction.user.id, resp["thread_id"], draft["content_hash"]) if draft else None
    parts = split_text(format_response(resp), MAX_LEN)
    for i, part in enumerate(parts):  # les boutons suivent le DERNIER message : tout le contenu a été affiché
        await interaction.followup.send(part, **({"view": view} if view and i == len(parts) - 1 else {}))


@bot.event
async def on_ready() -> None:
    await tree.sync()


def main() -> None:
    token = os.environ.get("DISCORD_BOT_TOKEN") or open(os.environ["DISCORD_BOT_TOKEN_FILE"]).read().strip()
    bot.run(token)


if __name__ == "__main__":
    main()
