"""Mercari Japan item lookup cog with per-user exchange rate and fee configuration."""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass
from typing import TYPE_CHECKING

import discord
from discord import app_commands
from discord.ext import commands

from utils.core import database
from utils.mercari_scraper import ItemSource, MercariItem

if TYPE_CHECKING:
    from utils.mercari_scraper import AsyncMercariScraper

logger = logging.getLogger(__name__)

PRICING_SETTING = "mercari_pricing"

# Default rates for users who have not configured /mercarirate:
# preferred users get JPY × 180 + 10 000 VND; everyone else gets JPY × 182 + 10 000 VND.
_PREFERRED_RATE_USERS: frozenset[int] = frozenset(
    {
        304351602637012992,
        602357018782597120,
        458547599947857920,
    }
)
DEFAULT_RATE = 182.0
PREFERRED_RATE = 180.0
DEFAULT_FEE_VND = 10_000


def _fmt_num(val: float) -> str:
    """Format a float cleanly without trailing `.0`."""
    return f"{int(val):,}" if float(val).is_integer() else f"{val:g}"


@dataclass(frozen=True)
class MercariPricing:
    """Per-user Mercari JPY -> VND pricing formula.

    Supports fixed VND fees, percentage fees (e.g. 5% = 0.05×), fixed JPY proxy/shipping
    fees, or any combination: ``round((jpy + fee_jpy) * rate * (1 + fee_percent/100) + fee_vnd)``.
    """

    rate: float
    fee_vnd: int = 0
    fee_percent: float = 0.0
    fee_jpy: int = 0

    def compute(self, jpy: int) -> int:
        base_vnd = (jpy + self.fee_jpy) * self.rate
        return round(base_vnd * (1.0 + self.fee_percent / 100.0) + self.fee_vnd)

    def format_formula(self) -> str:
        """Compact human-readable formula string for embeds and footers."""
        jpy_part = (
            f"(¥+{self.fee_jpy:,}) ×{_fmt_num(self.rate)}"
            if self.fee_jpy
            else f"×{_fmt_num(self.rate)}"
        )
        parts = [jpy_part]
        if self.fee_percent:
            parts.append(f"+{_fmt_num(self.fee_percent)}%")
        if self.fee_vnd:
            parts.append(f"+{self.fee_vnd:,}đ")
        return " ".join(parts)

    def to_json(self) -> str:
        return json.dumps(
            {
                "rate": self.rate,
                "fee_vnd": self.fee_vnd,
                "fee_percent": self.fee_percent,
                "fee_jpy": self.fee_jpy,
            }
        )

    @classmethod
    def from_json(cls, raw: str) -> MercariPricing | None:
        try:
            data = json.loads(raw)
            rate = float(data["rate"])
            fee_vnd = int(data.get("fee_vnd", 0))
            fee_percent = float(data.get("fee_percent", 0.0))
            fee_jpy = int(data.get("fee_jpy", 0))
        except (ValueError, TypeError, KeyError):
            return None
        if rate <= 0 or fee_vnd < 0 or fee_percent < 0 or fee_jpy < 0:
            return None
        return cls(rate=rate, fee_vnd=fee_vnd, fee_percent=fee_percent, fee_jpy=fee_jpy)


def default_pricing_for(user_id: int) -> MercariPricing:
    """Return the built-in default pricing for *user_id*."""
    rate = PREFERRED_RATE if user_id in _PREFERRED_RATE_USERS else DEFAULT_RATE
    return MercariPricing(rate=rate, fee_vnd=DEFAULT_FEE_VND)


async def get_user_pricing(user_id: int) -> tuple[MercariPricing, bool]:
    """Return `(pricing, is_custom)` for *user_id*, falling back to built-in defaults."""
    try:
        raw = await database.get_user_setting(user_id, PRICING_SETTING)
    except Exception:
        raw = None
    if raw:
        parsed = MercariPricing.from_json(raw)
        if parsed is not None:
            return parsed, True
    return default_pricing_for(user_id), False


def _compute_vnd_price(jpy: int, user_id: int, pricing: MercariPricing | None = None) -> int:
    active = pricing if pricing is not None else default_pricing_for(user_id)
    return active.compute(jpy)


def _build_item_embed(
    item: MercariItem, user_id: int, pricing: MercariPricing | None = None
) -> discord.Embed:
    active = pricing if pricing is not None else default_pricing_for(user_id)
    jpy = item.price
    vnd = active.compute(jpy)

    status_text = "Đã bán" if item.is_sold else "Còn hàng"
    embed_color = discord.Color.red() if item.is_sold else discord.Color.green()
    source_label = "Mercari Shops" if item.source == ItemSource.SHOPS else "Mercari C2C"
    formula_label = active.format_formula()

    embed = discord.Embed(
        title=(item.name or "Không có tên")[:256],
        url=item.item_url,
        color=embed_color,
    )
    embed.add_field(
        name="Giá gốc (JPY)",
        value=f"¥{jpy:,}",
        inline=True,
    )
    embed.add_field(
        name="Giá (VND)",
        value=f"{vnd:,} VND",
        inline=True,
    )
    embed.add_field(name="Trạng thái", value=status_text, inline=True)

    photos = item.photos or []
    if photos:
        embed.set_image(url=photos[0])
        if len(photos) > 1:
            embed.set_footer(text=f"{len(photos)} ảnh • {source_label} • {formula_label}")
        else:
            embed.set_footer(text=f"{source_label} • {formula_label}")
    elif item.thumbnail_url:
        embed.set_image(url=item.thumbnail_url)
        embed.set_footer(text=f"{source_label} • {formula_label}")
    else:
        embed.set_footer(text=f"Không có ảnh • {source_label} • {formula_label}")

    return embed


class MercariCog(commands.Cog):
    """Mercari Cog - Look up item info from a Mercari URL or item ID."""

    def __init__(self, bot: commands.Bot):
        self.bot = bot
        self._scraper: AsyncMercariScraper | None = None

    async def cog_unload(self) -> None:
        if self._scraper:
            scraper, self._scraper = self._scraper, None
            await scraper.close()

    def _ensure_scraper(self) -> AsyncMercariScraper:
        # Created on first use: mercapi/httpx stay unloaded until someone looks up a link
        if self._scraper is None:
            from utils.mercari_scraper import AsyncMercariScraper

            self._scraper = AsyncMercariScraper()
        return self._scraper

    async def _lookup(self, item_id_or_url: str, user_id: int) -> discord.Embed | str:
        scraper = self._ensure_scraper()
        try:
            item = await scraper.get_item(item_id_or_url)
        except Exception as e:
            logger.error("Mercari: lookup failed for %s: %s", item_id_or_url, e)
            return "Không thể lấy thông tin sản phẩm lúc này. Thử lại sau ít phút nhé."

        if not item:
            return "Không tìm thấy sản phẩm hoặc bị Mercari chặn."

        pricing, _ = await get_user_pricing(user_id)
        return _build_item_embed(item, user_id, pricing=pricing)

    @staticmethod
    async def _reply_slash_cooldown(interaction: discord.Interaction, error) -> None:
        if isinstance(error, app_commands.CommandOnCooldown):
            msg = f"Chờ **{error.retry_after:.1f}s** trước khi dùng lại."
            if interaction.response.is_done():
                await interaction.followup.send(msg, ephemeral=True)
            else:
                await interaction.response.send_message(msg, ephemeral=True)
        else:
            logger.error("Mercari slash error: %s", error)

    # Slash command: /mercari
    @app_commands.command(
        name="mercari",
        description="Tra cứu sản phẩm Mercari theo URL hoặc ID (C2C & Shops)",
    )
    @app_commands.describe(link="Link Mercari hoặc ID sản phẩm (m... hoặc Shops)")
    @app_commands.checks.cooldown(1, 5, key=lambda i: i.user.id)
    async def slash_mercari(self, interaction: discord.Interaction, link: str):
        await interaction.response.defer()
        result = await self._lookup(link, interaction.user.id)

        if isinstance(result, str):
            await interaction.followup.send(result, ephemeral=True)
        else:
            await interaction.followup.send(embed=result)

    @slash_mercari.error
    async def slash_mercari_error(self, interaction: discord.Interaction, error):
        await self._reply_slash_cooldown(interaction, error)

    # Slash command: /mercarirate
    @app_commands.command(
        name="mercarirate",
        description="Xem hoặc cài tỉ giá Yên và công mua hộ riêng cho /mercari",
    )
    @app_commands.describe(
        rate="Tỉ giá Yên -> VND (VD: 180, 185.5)",
        fee_vnd="Công cố định theo VND (VD: 10000, nhập 0 để tắt)",
        fee_percent="Công theo % giá mua (VD: 5 cho 5% = 0.05× giá mua, nhập 0 để tắt)",
        fee_jpy="Phí cố định theo Yên như phí sàn/ship nội địa (VD: 300, nhập 0 để tắt)",
        reset="Đặt lại về tỉ giá và công mặc định",
    )
    async def mercari_rate(
        self,
        interaction: discord.Interaction,
        rate: app_commands.Range[float, 1.0, 10000.0] | None = None,
        fee_vnd: app_commands.Range[int, 0, 10_000_000] | None = None,
        fee_percent: app_commands.Range[float, 0.0, 100.0] | None = None,
        fee_jpy: app_commands.Range[int, 0, 1_000_000] | None = None,
        reset: bool = False,
    ):
        user_id = interaction.user.id

        if reset:
            await database.delete_user_setting(user_id, PRICING_SETTING)
            pricing = default_pricing_for(user_id)
            await interaction.response.send_message(
                f"Đã đặt lại cấu hình `/mercari` về mặc định: **`{pricing.format_formula()}`** "
                f"(VD: ¥1,000 → **{pricing.compute(1000):,} VND**).",
                ephemeral=True,
            )
            return

        current, is_custom = await get_user_pricing(user_id)
        if rate is None and fee_vnd is None and fee_percent is None and fee_jpy is None:
            status = "tùy chỉnh" if is_custom else "mặc định"
            await interaction.response.send_message(
                f"Cấu hình `/mercari` hiện tại của bạn ({status}): **`{current.format_formula()}`**\n"
                f"• Tỉ giá: **{_fmt_num(current.rate)} VND/JPY**\n"
                f"• Công cố định (VND): **{current.fee_vnd:,} VND**\n"
                f"• Công phần trăm: **{_fmt_num(current.fee_percent)}%**\n"
                f"• Phí cố định (JPY): **¥{current.fee_jpy:,}**\n"
                f"Ví dụ: ¥1,000 → **{current.compute(1000):,} VND** · ¥5,000 → **{current.compute(5000):,} VND**",
                ephemeral=True,
            )
            return

        updated = MercariPricing(
            rate=rate if rate is not None else current.rate,
            fee_vnd=fee_vnd if fee_vnd is not None else current.fee_vnd,
            fee_percent=fee_percent if fee_percent is not None else current.fee_percent,
            fee_jpy=fee_jpy if fee_jpy is not None else current.fee_jpy,
        )
        await database.set_user_setting(user_id, PRICING_SETTING, updated.to_json())

        note = ""
        if updated.fee_percent > 0 and updated.fee_vnd > 0 and fee_vnd is None:
            note = "\n*Lưu ý: đang cộng cả công % lẫn công cố định VND — truyền thêm `fee_vnd:0` nếu shop chỉ tính %.*"

        await interaction.response.send_message(
            f"Đã lưu cấu hình `/mercari` của bạn: **`{updated.format_formula()}`**\n"
            f"Ví dụ: ¥1,000 → **{updated.compute(1000):,} VND** · ¥5,000 → **{updated.compute(5000):,} VND**{note}",
            ephemeral=True,
        )


async def setup(bot: commands.Bot):
    await bot.add_cog(MercariCog(bot))
