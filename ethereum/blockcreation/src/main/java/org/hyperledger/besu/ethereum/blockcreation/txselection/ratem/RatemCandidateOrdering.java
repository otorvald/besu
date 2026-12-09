/*
 * Copyright contributors to Hyperledger Besu.
 *
 * Licensed under the Apache License, Version 2.0 (the "License"); you may not use this file except in compliance with
 * the License. You may obtain a copy of the License at
 *
 * http://www.apache.org/licenses/LICENSE-2.0
 *
 * Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
 * an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
 * specific language governing permissions and limitations under the License.
 *
 * SPDX-License-Identifier: Apache-2.0
 */
package org.hyperledger.besu.ethereum.blockcreation.txselection.ratem;

import org.hyperledger.besu.datatypes.Address;
import org.hyperledger.besu.datatypes.Wei;
import org.hyperledger.besu.ethereum.core.ratem.RatemConfiguration;
import org.hyperledger.besu.ethereum.core.ratem.ResourceVector;
import org.hyperledger.besu.ethereum.eth.transactions.PendingTransaction;

import java.util.ArrayDeque;
import java.util.ArrayList;
import java.util.Comparator;
import java.util.HashMap;
import java.util.List;
import java.util.Map;
import java.util.Optional;
import java.util.PriorityQueue;
import java.util.function.Function;

/**
 * Orders the block candidates by the RATEM score:
 *
 * <pre>
 * Score(tx) = p / (1 + ω(R)) · min(1 + α·Δt, maxAgingMultiplier)
 * </pre>
 *
 * where {@code p} is the effective priority fee per gas, {@code ω(R)} the resource vector
 * normalized to the block budget and {@code Δt} the waiting time in the pool, in seconds.
 *
 * <p>The ordering is a k-way merge of the per-sender queues, so the transactions of the same sender
 * always stay in nonce order. The pool score (lowered when a transaction is penalized) takes
 * precedence over the RATEM score, to keep the pool penalization effective.
 */
public final class RatemCandidateOrdering {

  /**
   * Aging multiplier from which the priority of a transaction is considered boosted by aging, that
   * is when its priority at least doubled.
   */
  public static final double AGING_BOOST_THRESHOLD = 2.0;

  // a zero priority fee would cancel the aging and resource terms, as it happens on free gas
  // networks, so the fee is floored at 1 wei
  private static final double MIN_PRIORITY_FEE = 1.0;

  private RatemCandidateOrdering() {}

  /**
   * Computes the aging multiplier {@code min(1 + α·Δt, maxAgingMultiplier)}.
   *
   * @param addedAt when the transaction was added to the pool, in epoch millis
   * @param nowMillis the current time, in epoch millis
   * @param configuration the RATEM configuration
   * @return the aging multiplier
   */
  public static double agingMultiplier(
      final long addedAt, final long nowMillis, final RatemConfiguration configuration) {
    final double waitSeconds = Math.max(0L, nowMillis - addedAt) / 1000.0;
    return Math.min(
        1.0 + configuration.agingFactorAlpha() * waitSeconds, configuration.maxAgingMultiplier());
  }

  /**
   * Computes the RATEM score of a pending transaction.
   *
   * @param pendingTransaction the pending transaction
   * @param baseFee the base fee of the block being built, if any
   * @param nowMillis the current time, in epoch millis
   * @param configuration the RATEM configuration
   * @return the score
   */
  public static double score(
      final PendingTransaction pendingTransaction,
      final Optional<Wei> baseFee,
      final long nowMillis,
      final RatemConfiguration configuration) {
    return score(
        pendingTransaction,
        pendingTransaction.getResourceVector(),
        baseFee,
        nowMillis,
        configuration);
  }

  /**
   * Computes the RATEM score of a pending transaction with the given resource estimate.
   *
   * @param pendingTransaction the pending transaction
   * @param resources the resource estimate of the transaction
   * @param baseFee the base fee of the block being built, if any
   * @param nowMillis the current time, in epoch millis
   * @param configuration the RATEM configuration
   * @return the score
   */
  public static double score(
      final PendingTransaction pendingTransaction,
      final ResourceVector resources,
      final Optional<Wei> baseFee,
      final long nowMillis,
      final RatemConfiguration configuration) {
    final double priorityFee =
        Math.max(
            MIN_PRIORITY_FEE,
            pendingTransaction
                .getTransaction()
                .getEffectivePriorityFeePerGas(baseFee)
                .toBigInteger()
                .doubleValue());
    final double resourceWeight =
        configuration
            .timeModel()
            .map(model -> model.normalizedWeight(resources))
            .orElseGet(() -> resources.normalizedWeight(configuration.blockBudget()));
    return priorityFee
        / (1.0 + resourceWeight)
        * agingMultiplier(pendingTransaction.getAddedAt(), nowMillis, configuration);
  }

  /**
   * Orders the candidates by RATEM score, keeping the nonce order of each sender.
   *
   * @param candidates the candidates in the pool order
   * @param baseFee the base fee of the block being built, if any
   * @param nowMillis the current time, in epoch millis
   * @param configuration the RATEM configuration
   * @return the candidates in RATEM order
   */
  public static List<PendingTransaction> order(
      final List<PendingTransaction> candidates,
      final Optional<Wei> baseFee,
      final long nowMillis,
      final RatemConfiguration configuration) {
    return order(
        candidates, PendingTransaction::getResourceVector, baseFee, nowMillis, configuration);
  }

  /**
   * Orders the candidates by RATEM score, keeping the nonce order of each sender.
   *
   * @param candidates the candidates in the pool order
   * @param estimator the resource estimate of each candidate
   * @param baseFee the base fee of the block being built, if any
   * @param nowMillis the current time, in epoch millis
   * @param configuration the RATEM configuration
   * @return the candidates in RATEM order
   */
  public static List<PendingTransaction> order(
      final List<PendingTransaction> candidates,
      final Function<PendingTransaction, ResourceVector> estimator,
      final Optional<Wei> baseFee,
      final long nowMillis,
      final RatemConfiguration configuration) {

    final Map<Address, ArrayDeque<ScoredCandidate>> bySender = new HashMap<>();
    for (int i = 0; i < candidates.size(); i++) {
      final PendingTransaction candidate = candidates.get(i);
      bySender
          .computeIfAbsent(candidate.getSender(), unused -> new ArrayDeque<>())
          .add(
              new ScoredCandidate(
                  candidate,
                  score(candidate, estimator.apply(candidate), baseFee, nowMillis, configuration),
                  i));
    }

    final PriorityQueue<ArrayDeque<ScoredCandidate>> heads =
        new PriorityQueue<>(
            Math.max(1, bySender.size()),
            Comparator.comparing(ArrayDeque<ScoredCandidate>::peekFirst, ScoredCandidate.PRIORITY));
    for (final ArrayDeque<ScoredCandidate> senderQueue : bySender.values()) {
      if (senderQueue.size() > 1) {
        // the pool could interleave the txs of a sender with different pool scores
        final List<ScoredCandidate> sorted = new ArrayList<>(senderQueue);
        sorted.sort(Comparator.comparingLong(sc -> sc.pendingTransaction().getNonce()));
        senderQueue.clear();
        senderQueue.addAll(sorted);
      }
      heads.add(senderQueue);
    }

    final List<PendingTransaction> ordered = new ArrayList<>(candidates.size());
    while (!heads.isEmpty()) {
      final ArrayDeque<ScoredCandidate> senderQueue = heads.poll();
      ordered.add(senderQueue.pollFirst().pendingTransaction());
      if (!senderQueue.isEmpty()) {
        heads.add(senderQueue);
      }
    }
    return ordered;
  }

  private record ScoredCandidate(
      PendingTransaction pendingTransaction, double score, int originalIndex) {

    // higher pool score first, then higher RATEM score, then the original pool order
    static final Comparator<ScoredCandidate> PRIORITY =
        Comparator.comparingInt((ScoredCandidate sc) -> -sc.pendingTransaction().getScore())
            .thenComparing(Comparator.comparingDouble(ScoredCandidate::score).reversed())
            .thenComparingInt(ScoredCandidate::originalIndex);
  }
}
