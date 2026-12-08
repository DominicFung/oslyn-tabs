"""Small streaming page-turn network.

Audio frames (already log-mel) go through causal convolutions and a GRU.
Chart tokens for the current page and the next page go through an embedding
and a GRU. Each audio frame cross-attends to that chart and emits one logit.
The GRU state is an input so a later caller can stream, and a full page still
fits in one call because a page is only a few hundred frames at 10 Hz.
"""

from __future__ import annotations

from typing import Any

import torch
from torch import nn

from turn.chords import VOCAB_SIZE


class CausalConv1d(nn.Module):
    def __init__(self, channels_in: int, channels_out: int, kernel: int):
        super().__init__()
        self.left = kernel - 1
        self.conv = nn.Conv1d(channels_in, channels_out, kernel)

    def forward(self, sequence: torch.Tensor) -> torch.Tensor:
        return self.conv(nn.functional.pad(sequence, (self.left, 0)))


class PageTurnModel(nn.Module):
    def __init__(self, n_mels: int = 64, hidden: int = 96, vocab: int = VOCAB_SIZE, chart_dim: int = 64):
        super().__init__()
        self.hidden = hidden
        self.audio = nn.Sequential(
            CausalConv1d(n_mels, hidden, 5),
            nn.ReLU(),
            CausalConv1d(hidden, hidden, 5),
            nn.ReLU(),
            CausalConv1d(hidden, hidden, 3),
            nn.ReLU(),
        )
        self.gru = nn.GRU(hidden, hidden, num_layers=1, batch_first=True)
        self.embed = nn.Embedding(vocab, chart_dim, padding_idx=0)
        self.chart_gru = nn.GRU(chart_dim, chart_dim, batch_first=True)
        self.query = nn.Linear(hidden, chart_dim)
        self.key = nn.Linear(chart_dim, chart_dim)
        self.value = nn.Linear(chart_dim, chart_dim)
        self.drop = nn.Dropout(0.1)
        self.out = nn.Linear(hidden + chart_dim, 1)

    def forward(
        self,
        mel: torch.Tensor,
        chart: torch.Tensor,
        chart_mask: torch.Tensor,
        h0: torch.Tensor | None = None,
    ) -> tuple[torch.Tensor, torch.Tensor]:
        """
        mel: ``[batch, time, n_mels]``
        chart: ``[batch, chart_len]`` int64
        chart_mask: ``[batch, chart_len]`` 1 where a token is real
        h0: ``[1, batch, hidden]`` GRU state, or omitted for zeros
        returns logits ``[batch, time]`` and the next GRU state
        """
        mask = chart_mask.float()
        features = self.audio(mel.transpose(1, 2)).transpose(1, 2)
        if h0 is None:
            h0 = features.new_zeros(1, features.shape[0], self.hidden)
        sequenced, h_n = self.gru(features, h0)
        sequenced = self.drop(sequenced)
        chart_hidden, _ = self.chart_gru(self.embed(chart))
        query = self.query(sequenced)
        key = self.key(chart_hidden)
        value = self.value(chart_hidden)
        scores = torch.matmul(query, key.transpose(1, 2)) / (query.shape[-1] ** 0.5)
        scores = scores.masked_fill(mask[:, None, :] <= 0, -1.0e4)
        weights = torch.softmax(scores, dim=-1) * mask[:, None, :]
        context = torch.matmul(weights, value)
        logits = self.out(torch.cat([sequenced, context], dim=-1)).squeeze(-1)
        return logits, h_n


def build_model(cfg: dict[str, Any]) -> PageTurnModel:
    return PageTurnModel(
        n_mels=int(cfg["n_mels"]),
        hidden=int(cfg["hidden"]),
        vocab=VOCAB_SIZE,
        chart_dim=int(cfg["chart_dim"]),
    )


def turn_loss(logits: torch.Tensor, target: torch.Tensor, pos_weight: float) -> torch.Tensor:
    weights = 1.0 + (float(pos_weight) - 1.0) * target
    return nn.functional.binary_cross_entropy_with_logits(logits, target, weight=weights)


def parameter_count(model: nn.Module) -> int:
    return sum(param.numel() for param in model.parameters())
