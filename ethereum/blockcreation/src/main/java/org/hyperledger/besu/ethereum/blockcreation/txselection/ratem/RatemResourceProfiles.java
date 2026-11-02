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
import org.hyperledger.besu.ethereum.core.Transaction;
import org.hyperledger.besu.ethereum.core.ratem.ResourceVector;
import org.hyperledger.besu.ethereum.eth.transactions.PendingTransaction;
import org.hyperledger.besu.ethereum.eth.transactions.ratem.TransactionResourceEstimator;

import java.util.LinkedHashMap;
import java.util.Map;
import java.util.Optional;

import org.apache.tuweni.bytes.Bytes;

/**
 * Resource profiles learned from the transactions executed while building blocks, keyed by called
 * contract and method selector. They replace the static heuristic estimate once a method has been
 * executed at least once, so the budget pre-check and the ordering converge to the real costs.
 *
 * <p>The profile is an exponential moving average of the measured vectors, so it adapts to methods
 * whose cost depends on the arguments, while the post-execution check on the measured resources
 * keeps the block budget a hard limit anyway.
 */
public class RatemResourceProfiles {
  static final int DEFAULT_MAX_PROFILES = 10_000;
  // weight of the newest measurement in the moving average
  private static final double SMOOTHING = 0.3;
  private static final int SELECTOR_SIZE = 4;

  private final Map<ProfileKey, ResourceVector> profiles;

  public RatemResourceProfiles() {
    this(DEFAULT_MAX_PROFILES);
  }

  public RatemResourceProfiles(final int maxProfiles) {
    this.profiles =
        new LinkedHashMap<>(16, 0.75f, true) {
          @Override
          protected boolean removeEldestEntry(final Map.Entry<ProfileKey, ResourceVector> eldest) {
            return size() > maxProfiles;
          }
        };
  }

  /**
   * Returns the best known resource estimate of a pending transaction: the learned profile of the
   * called method if any, otherwise the static estimate computed when it was added to the pool.
   *
   * @param pendingTransaction the pending transaction
   * @return the resource estimate
   */
  public ResourceVector estimate(final PendingTransaction pendingTransaction) {
    return learned(pendingTransaction.getTransaction())
        .orElseGet(pendingTransaction::getResourceVector);
  }

  /**
   * Returns the best known resource estimate of a transaction.
   *
   * @param transaction the transaction
   * @return the resource estimate
   */
  public ResourceVector estimate(final Transaction transaction) {
    return learned(transaction).orElseGet(() -> TransactionResourceEstimator.estimate(transaction));
  }

  /**
   * Records the resources measured during the execution of a transaction.
   *
   * @param transaction the executed transaction
   * @param measured the measured resources
   */
  public synchronized void learn(final Transaction transaction, final ResourceVector measured) {
    final ProfileKey key = keyOf(transaction);
    if (key == null) {
      return;
    }
    profiles.merge(key, measured, RatemResourceProfiles::smooth);
  }

  private synchronized Optional<ResourceVector> learned(final Transaction transaction) {
    final ProfileKey key = keyOf(transaction);
    return key == null ? Optional.empty() : Optional.ofNullable(profiles.get(key));
  }

  synchronized int size() {
    return profiles.size();
  }

  private static ResourceVector smooth(final ResourceVector previous, final ResourceVector latest) {
    return new ResourceVector(
        smooth(previous.cpuCost(), latest.cpuCost()),
        smooth(previous.ioReadCost(), latest.ioReadCost()),
        smooth(previous.ioWriteCost(), latest.ioWriteCost()),
        smooth(previous.memoryCost(), latest.memoryCost()));
  }

  private static long smooth(final long previous, final long latest) {
    return Math.round(previous * (1 - SMOOTHING) + latest * SMOOTHING);
  }

  private static ProfileKey keyOf(final Transaction transaction) {
    // only contract calls are profiled: plain transfers already have an exact static estimate and
    // contract creations are not repeatable
    final Bytes payload = transaction.getPayload();
    if (transaction.getTo().isEmpty() || payload.size() < SELECTOR_SIZE) {
      return null;
    }
    return new ProfileKey(transaction.getTo().get(), payload.getInt(0));
  }

  private record ProfileKey(Address contract, int selector) {}
}
