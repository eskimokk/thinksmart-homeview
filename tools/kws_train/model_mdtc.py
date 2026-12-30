"""Streaming Causal MDTC (Multi-Scale Depthwise Temporal Convolution) KWS model.

Design goals:
  - 100% causal streaming with a single flat cache tensor `(B, hidden_dim, total_cache_len)`.
  - Receptive field = 152 frames (1.52 s @ 10 ms/frame), ideal for 4-syllable `小喵小喵`.
  - Global CMVN baked inside the model so runtime needs zero external stats files.
  - ~135K params (~560 KB FP32 ONNX) -> < 2 ms per 100 ms chunk on Cortex-A53.
  - Exact numerical equivalence between full-utterance training forward and chunked streaming ONNX forward.
"""

from __future__ import annotations

import torch
import torch.nn as nn


class CausalDSConvBlock(nn.Module):
    """Causal depthwise-separable dilated 1D conv block with explicit streaming cache."""

    def __init__(self, channels: int, kernel_size: int = 5, dilation: int = 1, dropout: float = 0.1) -> None:
        super().__init__()
        self.channels = channels
        self.kernel_size = kernel_size
        self.dilation = dilation
        self.cache_len = (kernel_size - 1) * dilation

        self.dw_conv = nn.Conv1d(
            channels,
            channels,
            kernel_size=kernel_size,
            dilation=dilation,
            groups=channels,
            padding=0,
            bias=False,
        )
        self.dw_bn = nn.BatchNorm1d(channels)
        self.pw_conv = nn.Conv1d(channels, channels, kernel_size=1, bias=False)
        self.pw_bn = nn.BatchNorm1d(channels)
        self.act = nn.SiLU()
        self.drop = nn.Dropout(dropout)

    def forward(self, x: torch.Tensor, cache: torch.Tensor) -> tuple[torch.Tensor, torch.Tensor]:
        """x: (B, C, T), cache: (B, C, cache_len) -> out: (B, C, T), new_cache: (B, C, cache_len)."""
        x_cat = torch.cat([cache, x], dim=2)
        new_cache = x_cat[:, :, -self.cache_len :]
        h = self.act(self.dw_bn(self.dw_conv(x_cat)))
        h = self.act(self.pw_bn(self.pw_conv(h)))
        h = self.drop(h)
        return x + h, new_cache


class StreamingMDTC(nn.Module):
    """Streaming MDTC wake-word detector returning per-frame logits (training) or probs (ONNX)."""

    DEFAULT_DILATIONS: tuple[int, ...] = (1, 1, 2, 4, 8, 1, 2, 4, 8, 1, 2, 4)

    def __init__(
        self,
        in_dim: int = 40,
        hidden_dim: int = 96,
        kernel_size: int = 5,
        dilations: tuple[int, ...] = DEFAULT_DILATIONS,
        dropout: float = 0.15,
    ) -> None:
        super().__init__()
        self.in_dim = in_dim
        self.hidden_dim = hidden_dim
        self.kernel_size = kernel_size
        self.dilations = tuple(dilations)

        # Global CMVN buffers (populated from training set before training/export)
        self.register_buffer("cmvn_mean", torch.zeros(in_dim, dtype=torch.float32))
        self.register_buffer("cmvn_istd", torch.ones(in_dim, dtype=torch.float32))

        self.in_proj = nn.Sequential(
            nn.Conv1d(in_dim, hidden_dim, kernel_size=1, bias=False),
            nn.BatchNorm1d(hidden_dim),
            nn.SiLU(),
        )
        self.blocks = nn.ModuleList(
            [CausalDSConvBlock(hidden_dim, kernel_size=kernel_size, dilation=d, dropout=dropout) for d in self.dilations]
        )
        self.cache_lens = [b.cache_len for b in self.blocks]
        self.total_cache_len = sum(self.cache_lens)

        # Skip-connection aggregation head (classic WeKws MDTC multi-scale readout)
        self.head = nn.Sequential(
            nn.Conv1d(hidden_dim, hidden_dim, kernel_size=1, bias=False),
            nn.BatchNorm1d(hidden_dim),
            nn.SiLU(),
            nn.Dropout(dropout),
            nn.Conv1d(hidden_dim, 1, kernel_size=1, bias=True),
        )

    def set_cmvn(self, mean: torch.Tensor, istd: torch.Tensor) -> None:
        self.cmvn_mean.copy_(mean.to(self.cmvn_mean.dtype))
        self.cmvn_istd.copy_(istd.to(self.cmvn_istd.dtype))

    def init_cache(self, batch_size: int = 1, device: torch.device | None = None) -> torch.Tensor:
        return torch.zeros(batch_size, self.hidden_dim, self.total_cache_len, dtype=torch.float32, device=device)

    def forward_logits(
        self,
        feats: torch.Tensor,
        cache: torch.Tensor | None = None,
    ) -> tuple[torch.Tensor, torch.Tensor]:
        """feats: (B, T, 40), cache: (B, H, total_cache_len) -> logits: (B, T), new_cache: (B, H, total_cache_len)."""
        bsz = feats.shape[0]
        if cache is None:
            cache = self.init_cache(bsz, device=feats.device)

        x = (feats - self.cmvn_mean) * self.cmvn_istd
        x = x.transpose(1, 2)  # (B, 40, T)
        h = self.in_proj(x)    # (B, H, T)

        new_caches: list[torch.Tensor] = []
        skip_sum = torch.zeros_like(h)
        offset = 0
        for blk, clen in zip(self.blocks, self.cache_lens):
            c_in = cache[:, :, offset : offset + clen]
            offset += clen
            h, c_out = blk(h, c_in)
            new_caches.append(c_out)
            skip_sum = skip_sum + h

        logits = self.head(skip_sum).squeeze(1)  # (B, T)
        next_cache = torch.cat(new_caches, dim=2)
        return logits, next_cache

    def forward(self, feats: torch.Tensor, cache: torch.Tensor) -> tuple[torch.Tensor, torch.Tensor]:
        """ONNX export entrypoint: returns (probs: (B, T), next_cache: (B, H, total_cache_len))."""
        logits, next_cache = self.forward_logits(feats, cache)
        return torch.sigmoid(logits), next_cache


def count_parameters(model: nn.Module) -> int:
    return sum(p.numel() for p in model.parameters() if p.requires_grad)
