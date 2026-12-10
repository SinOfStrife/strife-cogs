# Copyright (c) 2020-2026 PhenoM4n4n
# Copyright (c) 2023-2026 AAA3A
# Copyright (c) 2026 SinOfStrife
# Licensed under MIT

from __future__ import annotations

import asyncio
import logging
import re
from typing import Any, Dict, List, Literal, Optional, Set, Tuple, Union

import discord
from redbot.core import Config, app_commands, commands
from redbot.core.bot import Red

log = logging.getLogger("red.strifecogs.linkquoter")

LINK_REGEX = re.compile(
    r"(?<!\]\()https?:\/\/(?:(?:ptb|canary)\.)?discord(?:app)?\.com\/channels\/"
    r"(?P<guild_id>@me|[0-9]{15,21})\/(?P<channel_id>[0-9]{15,21})\/(?P<message_id>[0-9]{15,21})\/?",
    re.IGNORECASE,
)


def _clip(text: str, limit: int = 4000) -> str:
    if len(text) <= limit:
        return text
    return text[: limit - 1] + "…" if limit > 1 else text[:limit]


def _is_nsfw(channel: Union[discord.abc.GuildChannel, discord.Thread]) -> bool:
    if isinstance(channel, discord.Thread):
        parent = channel.parent
        return bool(parent and getattr(parent, "is_nsfw", lambda: False)())
    if hasattr(channel, "is_nsfw") and callable(channel.is_nsfw):
        return channel.is_nsfw()
    return bool(getattr(channel, "nsfw", False))


async def _ensure_bot_can_send(ctx: commands.Context) -> bool:
    if not ctx.guild:
        return False
    if not LinkQuoter._can_bot_send(ctx.channel, ctx.me):
        perm = "send_messages_in_threads" if isinstance(ctx.channel, discord.Thread) else "send_messages"
        raise commands.BotMissingPermissions([perm])
    return True


async def _ensure_bot_can_send_prefix(ctx: commands.Context) -> bool:
    if ctx.interaction is not None:
        return True
    return await _ensure_bot_can_send(ctx)


class QuoteDeleteView(discord.ui.View):
    def __init__(self, invoker_id: Optional[int] = None):
        super().__init__(timeout=None if invoker_id is None else 3600)
        self.invoker_id = invoker_id

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if self.invoker_id is not None and interaction.user.id == self.invoker_id:
            return True

        meta_user = getattr(getattr(interaction.message, "interaction_metadata", None), "user", None)
        if meta_user is not None and meta_user.id == interaction.user.id:
            return True

        channel = interaction.channel
        is_mod = False
        if channel and hasattr(channel, "permissions_for") and isinstance(interaction.user, discord.Member):
            is_mod = channel.permissions_for(interaction.user).manage_messages
        elif isinstance(interaction.user, discord.Member):
            is_mod = interaction.user.guild_permissions.manage_messages

        is_owner = await interaction.client.is_owner(interaction.user)

        if not (is_mod or is_owner):
            await interaction.response.send_message(
                "❌ Only the person who requested this quote or a moderator with Manage Messages can delete it.",
                ephemeral=True,
            )
            return False
        return True

    @discord.ui.button(emoji="🗑️", style=discord.ButtonStyle.secondary, custom_id="strifecogs:linkquoter:delete")
    async def delete_button(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        target_msg = interaction.message
        if target_msg is None:
            await interaction.response.send_message(
                "❌ Could not identify the quote message to delete.",
                ephemeral=True,
            )
            return

        await interaction.response.defer()
        try:
            await target_msg.delete()
            if self.invoker_id is not None:
                self.stop()
        except discord.NotFound:
            if self.invoker_id is not None:
                self.stop()
            try:
                await interaction.followup.send(
                    "⚠️ This quote was already deleted.",
                    ephemeral=True,
                )
            except discord.HTTPException:
                pass
        except discord.Forbidden:
            try:
                await interaction.followup.send(
                    "❌ I no longer have permission to delete this quote.",
                    ephemeral=True,
                )
            except discord.HTTPException:
                pass
        except discord.HTTPException:
            try:
                await interaction.followup.send(
                    "❌ Failed to delete this quote due to a Discord error.",
                    ephemeral=True,
                )
            except discord.HTTPException:
                pass


class LinkQuoter(commands.Cog):
    """Quotes Discord message links with rich previews, thread support, and flexible cross-server security."""

    __author__ = ["SinOfStrife"]
    __version__ = "3.1.20"
    __red_end_user_data_statement__ = "This cog does not persistently store personal data about users."

    def __init__(self, bot: Red):
        self.bot = bot
        self.config = Config.get_conf(self, identifier=839217482910, force_registration=True)

        default_guild = {
            "enabled": False,
            "delete_original": False,
            "cross_guild_mode": "off",
            "cross_guild_whitelist": [],
            "ignored_channels": [],
            "ignored_roles": [],
            "allowed_roles": [],
        }
        self.config.register_guild(**default_guild)

        self._cache: Dict[int, Dict[str, Any]] = {}
        self._cooldown = commands.CooldownMapping.from_cooldown(3, 10, commands.BucketType.channel)
        self._persistent_view: Optional[QuoteDeleteView] = None

        app_grp = getattr(self.linkquoteset, "app_command", None)
        if app_grp is not None and app_grp.default_permissions is None:
            app_grp.default_permissions = discord.Permissions(manage_guild=True)

    @staticmethod
    def _default_guild_cache() -> Dict[str, Any]:
        return {
            "enabled": False,
            "delete_original": False,
            "cross_guild_mode": "off",
            "cross_guild_whitelist": set(),
            "ignored_channels": set(),
            "ignored_roles": set(),
            "allowed_roles": set(),
        }

    def _get_cache(self, guild_id: int) -> Dict[str, Any]:
        return self._cache.setdefault(guild_id, self._default_guild_cache())

    def _read_cache(self, guild_id: int) -> Dict[str, Any]:
        return self._cache.get(guild_id) or self._default_guild_cache()

    async def cog_load(self) -> None:
        await self._build_cache()
        if self._persistent_view is None:
            self._persistent_view = QuoteDeleteView()
            self.bot.add_view(self._persistent_view)

    def cog_unload(self) -> None:
        if self._persistent_view is not None:
            self._persistent_view.stop()
            self._persistent_view = None
        self._cache.clear()

    async def _build_cache(self) -> None:
        self._cache.clear()
        guilds_data = await self.config.all_guilds()
        for guild_id, data in guilds_data.items():
            self._cache[guild_id] = {
                "enabled": data.get("enabled", False),
                "delete_original": data.get("delete_original", False),
                "cross_guild_mode": data.get("cross_guild_mode", "off"),
                "cross_guild_whitelist": set(data.get("cross_guild_whitelist", [])),
                "ignored_channels": set(data.get("ignored_channels", [])),
                "ignored_roles": set(data.get("ignored_roles", [])),
                "allowed_roles": set(data.get("allowed_roles", [])),
            }

    async def red_get_data_for_user(self, *, user_id: int) -> dict:
        return {}

    async def red_delete_data_for_user(
        self,
        *,
        requester: Literal["discord_deleted_user", "owner", "user", "user_strict"],
        user_id: int,
    ) -> None:
        return

    async def cog_command_error(self, ctx: commands.Context, error: commands.CommandError) -> None:
        if isinstance(error, commands.BotMissingPermissions):
            if not self._can_bot_send(ctx.channel, ctx.me):
                perm_label = "Send Messages in Threads" if isinstance(ctx.channel, discord.Thread) else "Send Messages"
                msg = f"❌ I need the **{perm_label}** permission in {ctx.channel.mention} to reply there."
                try:
                    if ctx.interaction is not None:
                        if not ctx.interaction.response.is_done():
                            await ctx.send(msg, ephemeral=True)
                        else:
                            await ctx.interaction.followup.send(msg, ephemeral=True)
                    else:
                        await ctx.author.send(msg)
                except discord.HTTPException:
                    pass
                return
        await self.bot.on_command_error(ctx, error, unhandled_by_cog=True)

    @staticmethod
    def _can_bot_send(channel: Any, me: Optional[discord.Member]) -> bool:
        if me is None or not hasattr(channel, "permissions_for"):
            return False
        perms = channel.permissions_for(me)
        if isinstance(channel, discord.Thread):
            return bool(getattr(perms, "send_messages_in_threads", perms.send_messages))
        return bool(perms.send_messages)

    @staticmethod
    def _is_supported_message_channel(channel: Any) -> bool:
        if isinstance(channel, discord.CategoryChannel):
            return False
        for unsupported_attr in ("DMChannel", "GroupChannel", "ForumChannel", "MediaChannel"):
            unsupported_cls = getattr(discord, unsupported_attr, None)
            if unsupported_cls is not None and isinstance(channel, unsupported_cls):
                return False

        allowed_types: Tuple[type, ...] = (discord.TextChannel, discord.Thread)
        for optional_attr in ("VoiceChannel", "StageChannel"):
            optional_cls = getattr(discord, optional_attr, None)
            if (
                optional_cls is not None
                and issubclass(optional_cls, discord.abc.Messageable)
                and hasattr(optional_cls, "fetch_message")
            ):
                allowed_types = allowed_types + (optional_cls,)

        return (
            isinstance(channel, allowed_types)
            and isinstance(channel, discord.abc.Messageable)
            and callable(getattr(channel, "fetch_message", None))
        )

    def _is_source_channel_ignored(self, guild: discord.Guild, target_channel: Any) -> bool:
        source_cache = self._read_cache(guild.id)
        ignored_channels = source_cache.get("ignored_channels", set())
        if not ignored_channels:
            return False
        if target_channel.id in ignored_channels:
            return True
        parent_id = getattr(target_channel, "parent_id", None)
        if parent_id is not None and parent_id in ignored_channels:
            return True
        category_id = getattr(target_channel, "category_id", None)
        if category_id is not None and category_id in ignored_channels:
            return True
        parent = getattr(target_channel, "parent", None)
        if parent is None and parent_id is not None:
            parent = guild.get_channel(parent_id)
        parent_category_id = getattr(parent, "category_id", None) if parent is not None else None
        if parent_category_id is not None and parent_category_id in ignored_channels:
            return True
        return False

    @staticmethod
    async def _send_admin(
        ctx: commands.Context,
        content: Optional[str] = None,
        *,
        embed: Optional[discord.Embed] = None,
    ) -> Optional[discord.Message]:
        kwargs: Dict[str, Any] = {"allowed_mentions": discord.AllowedMentions.none()}
        if embed is not None:
            kwargs["embed"] = embed
        if ctx.interaction is not None:
            kwargs["ephemeral"] = True
        if content is not None:
            return await ctx.send(content, **kwargs)
        return await ctx.send(**kwargs)

    async def _send_error(self, ctx: commands.Context, title: str, description: str) -> None:
        me = ctx.me
        if ctx.interaction is None and not self._can_bot_send(ctx.channel, me):
            return
        can_embed = bool(me is not None and hasattr(ctx.channel, "permissions_for") and ctx.channel.permissions_for(me).embed_links)
        is_slash = ctx.interaction is not None
        is_pre_defer_slash = is_slash and not ctx.interaction.response.is_done()

        kwargs: Dict[str, Any] = {"allowed_mentions": discord.AllowedMentions.none()}
        if is_pre_defer_slash:
            kwargs["ephemeral"] = True
        elif not is_slash:
            kwargs["delete_after"] = 7

        if can_embed:
            embed = discord.Embed(title=f"🛑 {title}", description=description, color=discord.Color.red())
            sent = await ctx.send(embed=embed, **kwargs)
        else:
            sent = await ctx.send(f"**🛑 {title}**\n{description}", **kwargs)

        if is_slash and not is_pre_defer_slash and sent is not None:
            try:
                await sent.delete(delay=7)
            except discord.HTTPException:
                pass

    async def _fetch_and_validate(
        self,
        requester: Union[discord.Member, discord.User],
        dest_channel: Union[discord.abc.GuildChannel, discord.Thread],
        guild_id_str: str,
        channel_id: int,
        message_id: int,
        *,
        is_manual: bool = False,
    ) -> Tuple[Optional[discord.Message], Optional[str]]:
        if guild_id_str.lower() == "@me":
            return None, "I can only quote messages from servers, not direct messages."

        guild_id = int(guild_id_str)
        target_guild = self.bot.get_guild(guild_id)
        if not target_guild:
            return None, "That message link belongs to a server I am not in."

        dest_guild = getattr(dest_channel, "guild", None)
        if dest_guild is None:
            return None, "I could not verify the destination server."

        is_cross_guild = target_guild.id != dest_guild.id
        if is_cross_guild:
            dest_cache = self._read_cache(dest_guild.id)
            source_cache = self._read_cache(target_guild.id)

            dest_mode = dest_cache.get("cross_guild_mode", "off")
            source_mode = source_cache.get("cross_guild_mode", "off")

            if dest_mode == "off" or source_mode == "off":
                return None, "Cross-server quoting is disabled for one or both servers."

            if dest_mode == "whitelist":
                if target_guild.id not in dest_cache.get("cross_guild_whitelist", set()):
                    return None, "This server has not whitelisted the source server."

            if source_mode == "whitelist":
                if dest_guild.id not in source_cache.get("cross_guild_whitelist", set()):
                    return None, "The source server requires explicit whitelist approval to quote its messages."

        target_channel = target_guild.get_channel_or_thread(channel_id)
        if not target_channel:
            try:
                target_channel = await self.bot.fetch_channel(channel_id)
            except (discord.NotFound, discord.Forbidden, discord.HTTPException):
                return None, "I could not find the channel or thread that message was sent in."

        if getattr(target_channel, "guild", None) is None or target_channel.guild.id != target_guild.id:
            return None, "The channel in that link does not belong to the specified server."

        if not self._is_supported_message_channel(target_channel):
            if isinstance(target_channel, discord.CategoryChannel):
                return None, "Category channels cannot contain messages to quote."
            return None, "That channel type does not support quoting messages."

        if is_cross_guild and self._is_source_channel_ignored(target_guild, target_channel):
            return None, "That channel or thread is ignored by the source server for cross-server quoting."

        if _is_nsfw(target_channel) and not _is_nsfw(dest_channel):
            return None, "Messages from NSFW channels cannot be quoted in non-NSFW channels."

        bot_member = target_guild.me
        if bot_member is None:
            return None, "I could not verify my permissions in the source server yet."
        bot_perms = target_channel.permissions_for(bot_member)
        if not (bot_perms.read_messages and bot_perms.read_message_history):
            return None, "I do not have permission to read messages in that channel."

        if is_cross_guild:
            source_member = target_guild.get_member(requester.id)
            if source_member is None and asyncio.iscoroutinefunction(getattr(target_guild, "fetch_member", None)):
                try:
                    source_member = await target_guild.fetch_member(requester.id)
                except (discord.NotFound, discord.Forbidden, discord.HTTPException):
                    source_member = None
            if source_member is None:
                return None, "You must be a member of the source server to quote messages from it."
            source_perms = target_channel.permissions_for(source_member)
            if not (source_perms.read_messages and source_perms.read_message_history):
                return None, "You do not have permission to view the channel that message was sent in."
        else:
            same_member = requester if isinstance(requester, discord.Member) else target_guild.get_member(requester.id)
            if same_member is None and asyncio.iscoroutinefunction(getattr(target_guild, "fetch_member", None)):
                try:
                    same_member = await target_guild.fetch_member(requester.id)
                except (discord.NotFound, discord.Forbidden, discord.HTTPException):
                    same_member = None
            if same_member is None:
                return None, "You do not have permission to view the channel that message was sent in."
            author_perms = target_channel.permissions_for(same_member)
            if not (author_perms.read_messages and author_perms.read_message_history):
                return None, "You do not have permission to view the channel that message was sent in."

        message = discord.utils.get(self.bot.cached_messages, id=message_id)
        if message is not None:
            msg_ch_id = getattr(getattr(message, "channel", None), "id", None)
            msg_guild_id = getattr(getattr(message, "guild", None), "id", None)
            if msg_ch_id != target_channel.id or (msg_guild_id is not None and msg_guild_id != target_guild.id):
                return None, "I couldn't find that message in the linked channel."

        if not message:
            try:
                message = await target_channel.fetch_message(message_id)
            except discord.NotFound:
                return None, "I couldn't find that message. It may have been deleted."
            except discord.Forbidden:
                return None, "I do not have access to read that message."
            except discord.HTTPException:
                return None, "Discord encountered an error while retrieving that message."

        return message, None

    def _build_quote_embed(
        self,
        message: discord.Message,
        commentary: Optional[str] = None,
        commenter: Optional[Union[discord.Member, discord.User]] = None,
        color: Optional[discord.Color] = None,
    ) -> discord.Embed:
        author = getattr(message, "author", None)
        raw_color = getattr(author, "color", None)
        embed_color = color or (raw_color if getattr(raw_color, "value", 0) != 0 else discord.Color.blurple())
        embed = discord.Embed(color=embed_color, timestamp=getattr(message, "created_at", None))

        channel = getattr(message, "channel", None)
        channel_name = getattr(channel, "name", None) or "unknown"
        if isinstance(channel, discord.Thread):
            parent_name = getattr(getattr(channel, "parent", None), "name", None) or "Unknown"
            footer_text = f"#{parent_name} ➔ 🧵 {channel_name}"
        else:
            footer_text = f"#{channel_name}"

        guild = getattr(message, "guild", None)
        if guild:
            guild_icon = getattr(getattr(guild, "icon", None), "url", None)
            embed.set_footer(text=_clip(f"{footer_text} • {guild.name}", 2048), icon_url=guild_icon)
        else:
            embed.set_footer(text=_clip(footer_text, 2048))

        author_name = getattr(author, "display_name", None) or getattr(author, "name", None) or "Unknown User"
        author_avatar = getattr(getattr(author, "display_avatar", None), "url", None)
        jump_url = getattr(message, "jump_url", None)
        embed.set_author(name=_clip(f"{author_name} said...", 256), icon_url=author_avatar, url=jump_url)

        description_parts = []
        if commentary:
            c_name = getattr(commenter, "display_name", None) or getattr(commenter, "name", None)
            name_tag = f"**{c_name}:** " if c_name else ""
            description_parts.append(f"💬 {name_tag}*\"{_clip(commentary, 400)}\"*")

        if hasattr(message, "poll") and message.poll:
            poll_question = getattr(getattr(message.poll, "question", None), "text", None)
            if poll_question:
                description_parts.append(f"📊 **Poll:** *\"{_clip(poll_question, 300)}\"*")

        body_text = message.content or getattr(message, "system_content", "")
        if body_text:
            description_parts.append(f">>> {_clip(body_text, 3500)}")

        all_attachments = list(message.attachments or [])
        all_stickers = list(message.stickers or [])
        all_embeds = list(message.embeds or [])

        snapshots = getattr(message, "message_snapshots", ()) or ()
        seen_att_ids = {att.id for att in all_attachments if hasattr(att, "id")}
        seen_sticker_ids = {stk.id for stk in all_stickers if hasattr(stk, "id")}
        has_snapshot_text = False
        for snapshot in snapshots:
            snap_content = getattr(snapshot, "content", None)
            if snap_content and snap_content.strip():
                snap_text = snap_content.strip()
                has_snapshot_text = True
                if not body_text or snap_text != body_text.strip():
                    description_parts.append(f"↪️ *Forwarded:*\n>>> {_clip(snap_text, 2500)}")
            for att in getattr(snapshot, "attachments", ()) or ():
                att_id = getattr(att, "id", None)
                if att_id is None or att_id not in seen_att_ids:
                    if att_id is not None:
                        seen_att_ids.add(att_id)
                    all_attachments.append(att)
            for stk in getattr(snapshot, "stickers", ()) or ():
                stk_id = getattr(stk, "id", None)
                if stk_id is None or stk_id not in seen_sticker_ids:
                    if stk_id is not None:
                        seen_sticker_ids.add(stk_id)
                    all_stickers.append(stk)
            for emb in getattr(snapshot, "embeds", ()) or ():
                all_embeds.append(emb)

        if not body_text and not has_snapshot_text and all_embeds:
            for emb in all_embeds[:2]:
                emb_parts = []
                if getattr(emb, "title", None):
                    emb_parts.append(f"**{emb.title}**")
                emb_desc = getattr(emb, "description", None)
                if emb_desc and emb_desc.strip():
                    emb_parts.append(_clip(emb_desc.strip(), 1500))
                if not emb_parts and getattr(emb, "fields", None):
                    for f in list(emb.fields)[:5]:
                        if getattr(f, "name", None) or getattr(f, "value", None):
                            emb_parts.append(f"**{f.name}:** {_clip(str(f.value), 200)}")
                if emb_parts:
                    description_parts.append("\n".join(emb_parts))

        image_url = None
        if all_attachments:
            for att in all_attachments:
                if att.filename.lower().endswith(("png", "jpg", "jpeg", "gif", "webp")) and not att.is_spoiler():
                    image_url = att.proxy_url or att.url
                    break

            shown_links = []
            curr_len = 0
            for a in all_attachments:
                tag = f"|| [{a.filename}]({a.url}) ||" if a.is_spoiler() else f"[{a.filename}]({a.url})"
                if curr_len + len(tag) + 2 > 950:
                    break
                shown_links.append(tag)
                curr_len += len(tag) + 2

            rem = len(all_attachments) - len(shown_links)
            if shown_links:
                val_text = ", ".join(shown_links) + (f" ... and {rem} more" if rem > 0 else "")
            else:
                val_text = f"{len(all_attachments)} attachment(s) (links too long to display)"
            embed.add_field(name="Attachments", value=_clip(val_text, 1024), inline=False)

        if not image_url and all_stickers:
            lottie_fmt = getattr(discord.StickerFormatType, "lottie", None)
            for sticker in all_stickers:
                if sticker.url:
                    embed.add_field(name="Sticker", value=_clip(f"[{sticker.name}]({sticker.url})", 1024), inline=False)
                    if (
                        (lottie_fmt is None or getattr(sticker, "format", None) != lottie_fmt)
                        and sticker.url.startswith(("http://", "https://"))
                    ):
                        image_url = sticker.url
                    break

        if not image_url and all_embeds:
            for e in all_embeds:
                if e.image and e.image.url and e.image.url.startswith(("http://", "https://")):
                    image_url = e.image.url
                    break
                elif e.thumbnail and e.thumbnail.url and e.thumbnail.url.startswith(("http://", "https://")):
                    image_url = e.thumbnail.url
                    break

        if image_url:
            embed.set_image(url=image_url)

        if jump_url:
            embed.add_field(name="Source", value=f"[Jump to Original Message]({jump_url})", inline=False)

        overhead = (
            len(embed.title or "")
            + len(embed.author.name or "")
            + len(embed.footer.text or "")
            + sum(len(f.name) + len(f.value) for f in embed.fields)
        )
        max_desc = max(0, min(4096, 5850 - overhead))
        if max_desc > 0:
            embed.description = _clip("\n\n".join(description_parts), max_desc) if description_parts else "*[Click link below to view contents]*"
        return embed

    async def _send_quote_with_fallback(
        self,
        send_target: Any,
        message: discord.Message,
        *,
        commentary: Optional[str] = None,
        commenter: Optional[Union[discord.Member, discord.User]] = None,
        view: Optional[discord.ui.View] = None,
    ) -> discord.Message:
        embed = self._build_quote_embed(message, commentary=commentary, commenter=commenter)
        kwargs: Dict[str, Any] = {"allowed_mentions": discord.AllowedMentions.none()}
        if view is not None:
            kwargs["view"] = view

        try:
            return await send_target.send(embed=embed, **kwargs)
        except discord.HTTPException as err:
            if err.status != 400 and err.code != 50035:
                raise

        embed.set_image(url=None)
        if embed.author.name:
            embed.set_author(name=embed.author.name, url=embed.author.url)
        if embed.footer.text:
            embed.set_footer(text=embed.footer.text)
        try:
            return await send_target.send(embed=embed, **kwargs)
        except discord.HTTPException as err:
            if err.status != 400 and err.code != 50035:
                raise

        author = getattr(message, "author", None)
        author_name = getattr(author, "display_name", None) or getattr(author, "name", None) or "Unknown User"
        minimal = discord.Embed(
            color=discord.Color.blurple(),
            timestamp=getattr(message, "created_at", None),
        )
        jump_url = getattr(message, "jump_url", None)
        minimal.set_author(name=_clip(f"{author_name} said...", 256), url=jump_url)
        parts: List[str] = []
        if commentary:
            c_name = getattr(commenter, "display_name", None) or getattr(commenter, "name", None)
            prefix = f"**{c_name}:** " if c_name else ""
            parts.append(f"💬 {prefix}*\"{_clip(commentary, 300)}\"*")
        body = getattr(message, "content", "") or getattr(message, "system_content", "")
        if body:
            parts.append(f">>> {_clip(body, 1500)}")
        minimal.description = "\n\n".join(parts) if parts else "*[Click link below to view contents]*"
        if jump_url:
            minimal.add_field(name="Source", value=f"[Jump to Original Message]({jump_url})", inline=False)
        return await send_target.send(embed=minimal, **kwargs)

    @commands.Cog.listener()
    async def on_guild_remove(self, guild: discord.Guild) -> None:
        self._cache.pop(guild.id, None)

    @commands.Cog.listener()
    async def on_message_without_command(self, message: discord.Message) -> None:
        if not message.guild or message.author.bot or message.webhook_id:
            return

        cog_disabled = getattr(self.bot, "cog_disabled_in_guild", None)
        if asyncio.iscoroutinefunction(cog_disabled) and await cog_disabled(self, message.guild):
            return

        eligible = getattr(self.bot, "message_eligible_as_command", None)
        if asyncio.iscoroutinefunction(eligible) and not await eligible(message):
            return

        guild_cache = self._read_cache(message.guild.id)
        if not guild_cache.get("enabled", False):
            return

        allowed_roles = guild_cache.get("allowed_roles", set())
        if allowed_roles and not any(role.id in allowed_roles for role in getattr(message.author, "roles", [])):
            return

        ignored_channels = guild_cache.get("ignored_channels", set())
        parent_id = getattr(message.channel, "parent_id", None)
        category_id = getattr(message.channel, "category_id", None)
        parent_obj = getattr(message.channel, "parent", None)
        if parent_obj is None and parent_id is not None:
            parent_obj = message.guild.get_channel(parent_id)
        parent_category_id = getattr(parent_obj, "category_id", None) if parent_obj is not None else None
        if (
            message.channel.id in ignored_channels
            or (parent_id is not None and parent_id in ignored_channels)
            or (category_id is not None and category_id in ignored_channels)
            or (parent_category_id is not None and parent_category_id in ignored_channels)
        ):
            return

        if any(role.id in guild_cache.get("ignored_roles", set()) for role in getattr(message.author, "roles", [])):
            return

        if "no quote" in message.content.lower():
            return

        me = message.guild.me
        if me is None or not hasattr(message.channel, "permissions_for"):
            return
        dest_perms = message.channel.permissions_for(me)
        if not (self._can_bot_send(message.channel, me) and dest_perms.embed_links):
            return

        target_match = None
        for match in LINK_REGEX.finditer(message.content):
            start, end = match.span()
            if start > 0 and end < len(message.content) and message.content[start - 1] == "<" and message.content[end] == ">":
                continue
            target_match = match
            break

        if not target_match:
            return

        bucket = self._cooldown.get_bucket(message)
        if bucket and bucket.update_rate_limit():
            return

        guild_id_str = target_match.group("guild_id")
        channel_id = int(target_match.group("channel_id"))
        message_id = int(target_match.group("message_id"))

        target_message, _ = await self._fetch_and_validate(
            message.author, message.channel, guild_id_str, channel_id, message_id, is_manual=False
        )
        if not target_message:
            return

        raw_commentary = (message.content[:target_match.start()] + message.content[target_match.end():]).strip()
        commentary = raw_commentary if raw_commentary else None

        view = QuoteDeleteView(invoker_id=message.author.id)
        try:
            await self._send_quote_with_fallback(
                message.channel,
                target_message,
                commentary=commentary,
                commenter=message.author,
                view=view,
            )
        except discord.HTTPException:
            view.stop()
            return

        if guild_cache.get("delete_original", False) and dest_perms.manage_messages:
            try:
                await message.delete()
            except (discord.NotFound, discord.Forbidden):
                pass

    @commands.check(_ensure_bot_can_send)
    @commands.cooldown(3, 10, commands.BucketType.channel)
    @commands.bot_has_permissions(embed_links=True)
    @commands.guild_only()
    @commands.hybrid_command(name="linkquote", aliases=["lq", "quote"])
    @app_commands.describe(link_and_commentary="Discord message link (+ optional commentary). Required for /linkquote.")
    async def linkquote(self, ctx: commands.Context, *, link_and_commentary: Optional[str] = None) -> None:
        """Quote a Discord message link (or reply when using prefix).

        You can either provide a direct message link, or reply to a message when using prefix commands. You can also add your own commentary text alongside the link.

        **Arguments:**
        • `[link_and_commentary]`: A Discord message link, optionally followed by your own commentary text. Required for `/linkquote`; for prefix, omit when replying to a message.

        **Examples:**
        • `[p]linkquote https://discord.com/channels/...`
        • `[p]linkquote https://discord.com/channels/... check this out!`
        • Reply to any message with: `[p]linkquote`
        """
        if not self._can_bot_send(ctx.channel, ctx.me):
            perm_label = "Send Messages in Threads" if isinstance(ctx.channel, discord.Thread) else "Send Messages"
            msg = f"❌ I need the **{perm_label}** permission in {ctx.channel.mention} to send quotes."
            try:
                if ctx.interaction is not None:
                    await ctx.send(msg, ephemeral=True)
                else:
                    await ctx.author.send(msg)
            except discord.HTTPException:
                pass
            return

        guild_cache = self._read_cache(ctx.guild.id)
        allowed_roles = guild_cache.get("allowed_roles", set())
        if allowed_roles and not any(role.id in allowed_roles for role in getattr(ctx.author, "roles", [])):
            if not await ctx.bot.is_owner(ctx.author):
                await self._send_error(ctx, "Permission Denied", "You do not have the required role to use LinkQuoter.")
                return

        target_text = link_and_commentary or ""
        match = LINK_REGEX.search(target_text)
        commentary = None

        if not match:
            if ctx.interaction is None and ctx.message.reference:
                if isinstance(ctx.message.reference.resolved, discord.DeletedReferencedMessage):
                    await self._send_error(ctx, "Quote Failed", "I couldn't find that message. It may have been deleted.")
                    return
                if isinstance(ctx.message.reference.resolved, discord.Message):
                    target_link = ctx.message.reference.resolved.jump_url
                    match = LINK_REGEX.search(target_link)
                elif ctx.message.reference.message_id and getattr(ctx.message.reference, "channel_id", None):
                    ref = ctx.message.reference
                    guild_id = ref.guild_id or ctx.guild.id
                    target_link = f"https://discord.com/channels/{guild_id}/{ref.channel_id}/{ref.message_id}"
                    match = LINK_REGEX.search(target_link)

            if match and target_text:
                commentary = target_text.strip()
        else:
            raw_commentary = (target_text[:match.start()] + target_text[match.end():]).strip()
            commentary = raw_commentary if raw_commentary else None

        if not match:
            missing_msg = (
                "Please provide a valid Discord message link (slash commands cannot use message replies)."
                if ctx.interaction is not None
                else "Please provide a valid message link or reply to a message."
            )
            await self._send_error(ctx, "Missing Link", missing_msg)
            return

        if ctx.interaction is not None:
            try:
                await ctx.defer()
            except discord.NotFound:
                return

        guild_id_str = match.group("guild_id")
        channel_id = int(match.group("channel_id"))
        message_id = int(match.group("message_id"))

        target_message, error_msg = await self._fetch_and_validate(
            ctx.author, ctx.channel, guild_id_str, channel_id, message_id, is_manual=True
        )
        if not target_message:
            await self._send_error(ctx, "Quote Failed", error_msg or "Could not retrieve that message.")
            return

        view = QuoteDeleteView(invoker_id=ctx.author.id)
        try:
            await self._send_quote_with_fallback(
                ctx,
                target_message,
                commentary=commentary,
                commenter=ctx.author,
                view=view,
            )
        except discord.HTTPException:
            view.stop()
            await self._send_error(ctx, "Quote Failed", "Discord rejected the quote embed.")

    @commands.check(_ensure_bot_can_send_prefix)
    @commands.admin_or_permissions(manage_guild=True)
    @commands.guild_only()
    @commands.hybrid_group(name="linkquoteset", aliases=("lqset",), invoke_without_command=True)
    @app_commands.default_permissions(manage_guild=True)
    async def linkquoteset(self, ctx: commands.Context) -> None:
        """Manage LinkQuoter settings for this server."""
        if ctx.interaction is not None:
            await self._send_admin(
                ctx,
                "Use one of the subcommands: `/linkquoteset toggle`, `delete`, `mode`, "
                "`whitelist`, `ignorechannel`, `ignorerole`, `allowrole`, or `settings`.",
            )
            return
        await ctx.send_help()

    @linkquoteset.command(name="toggle")
    async def linkquoteset_toggle(self, ctx: commands.Context) -> None:
        """Toggle automatic message link quoting in this server."""
        guild_cache = self._get_cache(ctx.guild.id)
        current = guild_cache.get("enabled", False)
        new_state = not current
        await self.config.guild(ctx.guild).enabled.set(new_state)
        guild_cache["enabled"] = new_state
        await self._send_admin(ctx, f"Automatic link quoting is now **{'enabled' if new_state else 'disabled'}**.")

    @linkquoteset.command(name="delete")
    async def linkquoteset_delete(self, ctx: commands.Context) -> None:
        """Toggle deleting the original link after auto-quoting (needs Manage Messages)."""
        guild_cache = self._get_cache(ctx.guild.id)
        current = guild_cache.get("delete_original", False)
        new_state = not current
        await self.config.guild(ctx.guild).delete_original.set(new_state)
        guild_cache["delete_original"] = new_state
        await self._send_admin(
            ctx,
            f"Deleting the original message after quoting is now **{'enabled' if new_state else 'disabled'}**.",
        )

    @linkquoteset.command(name="mode")
    @app_commands.describe(mode="off = disabled | whitelist = approved servers | public = any mutual member")
    async def linkquoteset_mode(self, ctx: commands.Context, mode: Literal["off", "whitelist", "public"]) -> None:
        """Set cross-server quoting mode: off, whitelist, or public."""
        guild_cache = self._get_cache(ctx.guild.id)
        await self.config.guild(ctx.guild).cross_guild_mode.set(mode)
        guild_cache["cross_guild_mode"] = mode

        if mode == "public":
            await self._send_admin(
                ctx,
                "⚠️ **Cross-server mode set to PUBLIC.**\n"
                "Any other public server can now quote messages from this guild (for members who have permission to view those source channels). "
                "Use `[p]linkquoteset ignorechannel` to block specific channels or categories from cross-server quoting.",
            )
        else:
            await self._send_admin(ctx, f"Cross-server quoting mode has been set to **{mode}**.")

    @linkquoteset.command(name="whitelist")
    @app_commands.describe(server_id="Numeric server ID to toggle (both servers must allow each other).")
    async def linkquoteset_whitelist(self, ctx: commands.Context, server_id: str) -> None:
        """Add or remove a server ID for cross-server quoting."""
        raw_id = server_id.strip()
        if not raw_id.isdigit():
            await self._send_admin(ctx, "❌ Please provide a valid numeric server ID.")
            return

        target_id = int(raw_id)
        if target_id == ctx.guild.id:
            await self._send_admin(ctx, "❌ This server is already permitted to quote its own messages by default.")
            return

        guild_cache = self._get_cache(ctx.guild.id)
        allowed: Set[int] = guild_cache.setdefault("cross_guild_whitelist", set())

        if target_id in allowed:
            async with self.config.guild(ctx.guild).cross_guild_whitelist() as w:
                if target_id in w:
                    w.remove(target_id)
            allowed.discard(target_id)
            await self._send_admin(ctx, f"Removed server ID `{target_id}` from whitelist.")
        else:
            async with self.config.guild(ctx.guild).cross_guild_whitelist() as w:
                if target_id not in w:
                    w.append(target_id)
            allowed.add(target_id)
            await self._send_admin(ctx, f"Added server ID `{target_id}` to whitelist.")

    @linkquoteset.command(name="ignorechannel")
    @app_commands.describe(channel="Channel, thread, or category to toggle (blocks threads beneath it too).")
    async def linkquoteset_ignorechannel(
        self,
        ctx: commands.Context,
        channel: Union[
            discord.TextChannel,
            discord.Thread,
            discord.VoiceChannel,
            discord.StageChannel,
            discord.CategoryChannel,
            discord.ForumChannel,
        ],
    ) -> None:
        """Ignore or un-ignore a channel/thread from auto-quoting and cross-server source quoting."""
        guild_cache = self._get_cache(ctx.guild.id)
        ignored = guild_cache.setdefault("ignored_channels", set())

        if channel.id in ignored:
            async with self.config.guild(ctx.guild).ignored_channels() as chs:
                if channel.id in chs:
                    chs.remove(channel.id)
            ignored.discard(channel.id)
            await self._send_admin(
                ctx,
                f"Removed {channel.mention} from ignored channels (destination auto-quoting and cross-server source quoting allowed).",
            )
        else:
            async with self.config.guild(ctx.guild).ignored_channels() as chs:
                if channel.id not in chs:
                    chs.append(channel.id)
            ignored.add(channel.id)
            await self._send_admin(
                ctx,
                f"Ignored {channel.mention} (and threads beneath it): links posted here won't auto-quote, "
                "and other servers cannot cross-server quote messages from here.",
            )

    @linkquoteset.command(name="ignorerole")
    @app_commands.describe(role="Role whose links are skipped by auto-quoting (does not block manual quoting).")
    async def linkquoteset_ignorerole(self, ctx: commands.Context, role: discord.Role) -> None:
        """Ignore or un-ignore a role from automatic link quoting."""
        guild_cache = self._get_cache(ctx.guild.id)
        ignored = guild_cache.setdefault("ignored_roles", set())

        if role.id in ignored:
            async with self.config.guild(ctx.guild).ignored_roles() as rls:
                if role.id in rls:
                    rls.remove(role.id)
            ignored.discard(role.id)
            await self._send_admin(
                ctx,
                f"Auto-quoting will now process links from roles named **{role.name}**.",
            )
        else:
            async with self.config.guild(ctx.guild).ignored_roles() as rls:
                if role.id not in rls:
                    rls.append(role.id)
            ignored.add(role.id)
            await self._send_admin(
                ctx,
                f"Auto-quoting will now ignore links from roles named **{role.name}**.",
            )

    @linkquoteset.command(name="allowrole")
    @app_commands.describe(role="Role to allow or remove (leave list empty so everyone can quote).")
    async def linkquoteset_allowrole(self, ctx: commands.Context, role: discord.Role) -> None:
        """Allow or un-allow a role to use LinkQuoter (restricts quoting to these roles)."""
        guild_cache = self._get_cache(ctx.guild.id)
        allowed = guild_cache.setdefault("allowed_roles", set())

        if role.id in allowed:
            async with self.config.guild(ctx.guild).allowed_roles() as rls:
                if role.id in rls:
                    rls.remove(role.id)
            allowed.discard(role.id)
            await self._send_admin(ctx, f"Removed **{role.name}** from the allowed roles list.")
        else:
            async with self.config.guild(ctx.guild).allowed_roles() as rls:
                if role.id not in rls:
                    rls.append(role.id)
            allowed.add(role.id)
            await self._send_admin(
                ctx,
                f"Added **{role.name}** to the allowed roles list.\n"
                f"*(Only members with allowed roles can quote links when this list is not empty).*",
            )

    @linkquoteset.command(name="settings", aliases=["showsettings"])
    async def linkquoteset_settings(self, ctx: commands.Context) -> None:
        """Display active LinkQuoter settings for this server."""
        data = self._read_cache(ctx.guild.id)
        enabled = data.get("enabled", False)
        delete_orig = data.get("delete_original", False)
        mode = data.get("cross_guild_mode", "off")
        whitelisted = data.get("cross_guild_whitelist", set())
        ignored_chs = data.get("ignored_channels", set())
        ignored_roles = data.get("ignored_roles", set())
        allowed_roles = data.get("allowed_roles", set())

        ch_text = ", ".join(f"<#{cid}>" for cid in ignored_chs) if ignored_chs else "None"
        ignored_role_text = ", ".join(f"<@&{rid}>" for rid in ignored_roles) if ignored_roles else "None"
        allowed_role_text = ", ".join(f"<@&{rid}>" for rid in allowed_roles) if allowed_roles else "All Roles (Open)"
        wl_text = ", ".join(f"`{gid}`" for gid in whitelisted) if whitelisted else "None"

        can_embed = bool(ctx.me is not None and hasattr(ctx.channel, "permissions_for") and ctx.channel.permissions_for(ctx.me).embed_links)
        if can_embed:
            embed = discord.Embed(title=f"LinkQuoter Settings — {ctx.guild.name}", color=await ctx.embed_color())
            embed.add_field(name="Auto-Quoting", value="Enabled" if enabled else "Disabled", inline=True)
            embed.add_field(name="Delete Original Link", value="Enabled" if delete_orig else "Disabled", inline=True)
            embed.add_field(name="Cross-Server Mode", value=mode.capitalize(), inline=True)
            embed.add_field(name="Server Whitelist", value=_clip(wl_text, 1024), inline=False)
            embed.add_field(name="Allowed Roles", value=_clip(allowed_role_text, 1024), inline=False)
            embed.add_field(name="Ignored Channels", value=_clip(ch_text, 1024), inline=False)
            embed.add_field(name="Ignored Roles", value=_clip(ignored_role_text, 1024), inline=False)
            await self._send_admin(ctx, embed=embed)
        else:
            msg = (
                f"**LinkQuoter Settings — {ctx.guild.name}**\n"
                f"• Auto-Quoting: {'Enabled' if enabled else 'Disabled'}\n"
                f"• Delete Original Link: {'Enabled' if delete_orig else 'Disabled'}\n"
                f"• Cross-Server Mode: {mode.capitalize()}\n"
                f"• Server Whitelist: {_clip(wl_text, 250)}\n"
                f"• Allowed Roles: {_clip(allowed_role_text, 250)}\n"
                f"• Ignored Channels: {_clip(ch_text, 250)}\n"
                f"• Ignored Roles: {_clip(ignored_role_text, 250)}"
            )
            await self._send_admin(ctx, _clip(msg, 1900))
