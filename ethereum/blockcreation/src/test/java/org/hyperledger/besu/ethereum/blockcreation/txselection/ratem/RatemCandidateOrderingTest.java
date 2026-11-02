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

import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.within;

import org.hyperledger.besu.crypto.KeyPair;
import org.hyperledger.besu.crypto.SignatureAlgorithmFactory;
import org.hyperledger.besu.datatypes.Address;
import org.hyperledger.besu.datatypes.Wei;
import org.hyperledger.besu.ethereum.core.TransactionTestFixture;
import org.hyperledger.besu.ethereum.core.ratem.RatemConfiguration;
import org.hyperledger.besu.ethereum.eth.transactions.PendingTransaction;

import java.util.List;
import java.util.Optional;

import org.apache.tuweni.bytes.Bytes;
import org.apache.tuweni.bytes.Bytes32;
import org.junit.jupiter.api.Test;

public class RatemCandidateOrderingTest {
  private static final long NOW = 1_700_000_000_000L;
  private static final RatemConfiguration CONFIG =
      RatemConfiguration.enabled(RatemConfiguration.DEFAULT_BLOCK_BUDGET, 0.15, 256);
  private static final Bytes HEAVY_PAYLOAD =
      Bytes.concatenate(Bytes.fromHexString("0xdeadbeef"), Bytes32.leftPad(Bytes.of(1)));

  private final KeyPair senderA = SignatureAlgorithmFactory.getInstance().generateKeyPair();
  private final KeyPair senderB = SignatureAlgorithmFactory.getInstance().generateKeyPair();

  @Test
  public void agingMultiplierGrowsLinearlyAndIsCapped() {
    assertThat(RatemCandidateOrdering.agingMultiplier(NOW, NOW, CONFIG)).isEqualTo(1.0);
    assertThat(RatemCandidateOrdering.agingMultiplier(NOW - 10_000, NOW, CONFIG))
        .isCloseTo(2.5, within(1e-9));
    assertThat(RatemCandidateOrdering.agingMultiplier(NOW - 3_600_000, NOW, CONFIG))
        .isEqualTo(RatemConfiguration.DEFAULT_MAX_AGING_MULTIPLIER);
    // clock skew must not lower the priority
    assertThat(RatemCandidateOrdering.agingMultiplier(NOW + 5_000, NOW, CONFIG)).isEqualTo(1.0);
  }

  @Test
  public void scoreFollowsTheRatemFormula() {
    final PendingTransaction tx = pending(senderA, 0, Wei.of(11), 21_000, Bytes.EMPTY, NOW - 2_000);
    final double expected =
        10.0 / (1.0 + tx.getResourceVector().normalizedWeight(CONFIG.blockBudget())) * 1.3;

    assertThat(RatemCandidateOrdering.score(tx, Optional.of(Wei.ONE), NOW, CONFIG))
        .isCloseTo(expected, within(1e-9));
  }

  @Test
  public void heavierTransactionWithSameFeeIsOrderedAfter() {
    final PendingTransaction heavy = pending(senderA, 0, Wei.of(11), 500_000, HEAVY_PAYLOAD, NOW);
    final PendingTransaction light = pending(senderB, 0, Wei.of(11), 21_000, Bytes.EMPTY, NOW);

    assertThat(
            RatemCandidateOrdering.order(List.of(heavy, light), Optional.of(Wei.ONE), NOW, CONFIG))
        .containsExactly(light, heavy);
  }

  @Test
  public void transactionsOfTheSameSenderKeepTheNonceOrder() {
    // nonce 0 is cheap and heavy, nonce 1 is the most valuable tx, but it cannot overtake nonce 0
    final PendingTransaction a0 = pending(senderA, 0, Wei.of(2), 500_000, HEAVY_PAYLOAD, NOW);
    final PendingTransaction a1 = pending(senderA, 1, Wei.of(1000), 21_000, Bytes.EMPTY, NOW);
    final PendingTransaction b0 = pending(senderB, 0, Wei.of(50), 21_000, Bytes.EMPTY, NOW);

    final List<PendingTransaction> ordered =
        RatemCandidateOrdering.order(List.of(a1, b0, a0), Optional.of(Wei.ONE), NOW, CONFIG);

    assertThat(ordered).containsExactly(b0, a0, a1);
  }

  @Test
  public void zeroFeeTransactionsAreStillOrderedByResourcesAndAge() {
    final PendingTransaction heavy = pending(senderA, 0, Wei.ONE, 500_000, HEAVY_PAYLOAD, NOW);
    final PendingTransaction oldLight =
        pending(senderB, 0, Wei.ONE, 21_000, Bytes.EMPTY, NOW - 30_000);

    assertThat(RatemCandidateOrdering.score(oldLight, Optional.of(Wei.ONE), NOW, CONFIG))
        .isGreaterThan(RatemCandidateOrdering.score(heavy, Optional.of(Wei.ONE), NOW, CONFIG));
  }

  private static PendingTransaction pending(
      final KeyPair sender,
      final long nonce,
      final Wei gasPrice,
      final long gasLimit,
      final Bytes payload,
      final long addedAt) {
    return PendingTransaction.newPendingTransaction(
        new TransactionTestFixture()
            .nonce(nonce)
            .gasPrice(gasPrice)
            .gasLimit(gasLimit)
            .payload(payload)
            .to(Optional.of(Address.fromHexString("0x1234")))
            .createTransaction(sender),
        false,
        false,
        (byte) 0,
        addedAt);
  }
}
