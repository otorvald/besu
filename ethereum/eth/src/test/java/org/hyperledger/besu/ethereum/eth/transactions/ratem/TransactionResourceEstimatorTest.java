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
package org.hyperledger.besu.ethereum.eth.transactions.ratem;

import static org.assertj.core.api.Assertions.assertThat;

import org.hyperledger.besu.crypto.KeyPair;
import org.hyperledger.besu.crypto.SignatureAlgorithmFactory;
import org.hyperledger.besu.datatypes.AccessListEntry;
import org.hyperledger.besu.datatypes.Address;
import org.hyperledger.besu.datatypes.TransactionType;
import org.hyperledger.besu.datatypes.Wei;
import org.hyperledger.besu.ethereum.core.Transaction;
import org.hyperledger.besu.ethereum.core.TransactionTestFixture;
import org.hyperledger.besu.ethereum.core.ratem.ResourceVector;

import java.util.List;
import java.util.Optional;
import java.util.stream.IntStream;

import org.apache.tuweni.bytes.Bytes;
import org.apache.tuweni.bytes.Bytes32;
import org.junit.jupiter.api.Test;

public class TransactionResourceEstimatorTest {
  private static final KeyPair KEYS = SignatureAlgorithmFactory.getInstance().generateKeyPair();
  private static final Address CONTRACT = Address.fromHexString("0x1234");
  private static final Bytes ERC20_TRANSFER_PAYLOAD =
      Bytes.concatenate(
          Bytes.fromHexString("0xa9059cbb"),
          Bytes32.leftPad(CONTRACT.getBytes()),
          Bytes32.leftPad(Bytes.of(1)));
  private static final Bytes UNKNOWN_CALL_PAYLOAD =
      Bytes.concatenate(Bytes.fromHexString("0xdeadbeef"), Bytes32.leftPad(Bytes.of(1)));

  @Test
  public void plainTransferIsLevelZero() {
    final Transaction tx =
        new TransactionTestFixture().to(Optional.of(CONTRACT)).createTransaction(KEYS);

    assertThat(TransactionResourceEstimator.estimate(tx))
        .isEqualTo(TransactionResourceEstimator.SIMPLE_TRANSFER);
    assertThat(TransactionResourceEstimator.SIMPLE_TRANSFER.ioReadCost()).isEqualTo(2);
    assertThat(TransactionResourceEstimator.SIMPLE_TRANSFER.ioWriteCost()).isEqualTo(2);
  }

  @Test
  public void accessListIoIsProportionalToDeclaredItems() {
    final ResourceVector small = estimateWithAccessList(1, 2);
    final ResourceVector large = estimateWithAccessList(3, 10);

    // 3 base reads + addresses + storage keys
    assertThat(small.ioReadCost()).isEqualTo(3 + 1 + 2);
    assertThat(large.ioReadCost()).isEqualTo(3 + 3 + 30);
    // 1 base write + half of the storage keys
    assertThat(small.ioWriteCost()).isEqualTo(1 + 1);
    assertThat(large.ioWriteCost()).isEqualTo(1 + 15);
  }

  @Test
  public void knownErc20TransferUsesCalibratedConstants() {
    final Transaction tx =
        new TransactionTestFixture()
            .to(Optional.of(CONTRACT))
            .gasLimit(10_000_000)
            .payload(ERC20_TRANSFER_PAYLOAD)
            .createTransaction(KEYS);

    // the calibrated profile does not depend on the (over-estimated) gas limit
    assertThat(TransactionResourceEstimator.estimate(tx))
        .isEqualTo(TransactionResourceEstimator.ERC20_TRANSFER);
  }

  @Test
  public void unknownCallIsPessimisticAndGrowsWithGasLimit() {
    final ResourceVector small = estimateUnknownCall(100_000);
    final ResourceVector large = estimateUnknownCall(1_000_000);

    assertThat(small.ioWriteCost())
        .isGreaterThan(TransactionResourceEstimator.ERC20_TRANSFER.ioWriteCost());
    assertThat(large.cpuCost()).isEqualTo(1_000_000);
    assertThat(large.ioReadCost()).isGreaterThan(small.ioReadCost());
    assertThat(large.ioWriteCost()).isGreaterThan(small.ioWriteCost());
    assertThat(large.memoryCost()).isGreaterThan(small.memoryCost());
  }

  @Test
  public void contractCreationWritesTheNewAccount() {
    final Transaction call =
        new TransactionTestFixture()
            .to(Optional.of(CONTRACT))
            .gasLimit(200_000)
            .payload(UNKNOWN_CALL_PAYLOAD)
            .createTransaction(KEYS);
    final Transaction creation =
        new TransactionTestFixture()
            .to(Optional.empty())
            .gasLimit(200_000 + 32_000)
            .payload(UNKNOWN_CALL_PAYLOAD)
            .createTransaction(KEYS);

    assertThat(TransactionResourceEstimator.estimate(creation).ioWriteCost())
        .isEqualTo(TransactionResourceEstimator.estimate(call).ioWriteCost() + 2);
  }

  private static ResourceVector estimateUnknownCall(final long gasLimit) {
    return TransactionResourceEstimator.estimate(
        new TransactionTestFixture()
            .to(Optional.of(CONTRACT))
            .gasLimit(gasLimit)
            .payload(UNKNOWN_CALL_PAYLOAD)
            .createTransaction(KEYS));
  }

  private static ResourceVector estimateWithAccessList(
      final int addresses, final int keysPerAddress) {
    final List<AccessListEntry> accessList =
        IntStream.range(0, addresses)
            .mapToObj(
                a ->
                    new AccessListEntry(
                        Address.fromHexString(String.format("0x%040x", a + 1)),
                        IntStream.range(0, keysPerAddress)
                            .mapToObj(k -> Bytes32.leftPad(Bytes.ofUnsignedInt(k)))
                            .toList()))
            .toList();
    return TransactionResourceEstimator.estimate(
        new TransactionTestFixture()
            .type(TransactionType.EIP1559)
            .maxFeePerGas(Optional.of(Wei.of(10)))
            .maxPriorityFeePerGas(Optional.of(Wei.ONE))
            .to(Optional.of(CONTRACT))
            .gasLimit(500_000)
            .payload(UNKNOWN_CALL_PAYLOAD)
            .accessList(accessList)
            .createTransaction(KEYS));
  }
}
