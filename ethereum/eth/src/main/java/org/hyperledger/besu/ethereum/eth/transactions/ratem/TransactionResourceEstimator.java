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

import org.hyperledger.besu.datatypes.AccessListEntry;
import org.hyperledger.besu.ethereum.core.Transaction;
import org.hyperledger.besu.ethereum.core.ratem.ResourceVector;

import java.util.List;

import org.apache.tuweni.bytes.Bytes;

/**
 * Static, heuristic estimator of the resources a transaction consumes. It never executes the EVM,
 * so it is cheap enough to run once per transaction when it is admitted to the pool.
 *
 * <p>The estimation is layered:
 *
 * <ol>
 *   <li>Level 0, plain value transfers: fixed minimal vector (2 balance reads, 2 balance writes).
 *   <li>Level 1, transactions with an access list: I/O proportional to the declared addresses and
 *       storage keys.
 *   <li>Level 2, contract calls without an access list: calibrated constants for well known method
 *       selectors, otherwise a pessimistic upper bound derived from the gas limit and payload.
 * </ol>
 */
public final class TransactionResourceEstimator {

  /** Gas-equivalent CPU cost of the intrinsic part of any transaction. */
  static final long TX_BASE_GAS = 21_000L;

  /** Level 0: a plain value transfer reads and writes the sender and the recipient balances. */
  public static final ResourceVector SIMPLE_TRANSFER = new ResourceVector(TX_BASE_GAS, 2, 2, 0);

  /** ERC-20 {@code transfer(address,uint256)}. */
  static final ResourceVector ERC20_TRANSFER = new ResourceVector(30_000L, 5, 4, 8);

  /** ERC-20 {@code transferFrom(address,address,uint256)}, also updates the allowance. */
  static final ResourceVector ERC20_TRANSFER_FROM = new ResourceVector(36_000L, 6, 5, 8);

  /** ERC-20 {@code approve(address,uint256)}. */
  static final ResourceVector ERC20_APPROVE = new ResourceVector(26_000L, 4, 3, 8);

  private static final int ERC20_TRANSFER_SELECTOR = 0xa9059cbb;
  private static final int ERC20_TRANSFER_FROM_SELECTOR = 0x23b872dd;
  private static final int ERC20_APPROVE_SELECTOR = 0x095ea7b3;
  private static final int SELECTOR_SIZE = 4;
  private static final int ABI_WORD_SIZE = 32;

  // Base I/O of every contract call: sender account, callee account and callee code are read,
  // sender account (nonce and fee) is written.
  private static final long CALL_BASE_READS = 3;
  private static final long CALL_BASE_WRITES = 1;
  // Contract creation additionally writes the new account and its code.
  private static final long CREATION_EXTRA_WRITES = 2;

  // Intrinsic gas components, used to infer the gas left for execution.
  private static final long CREATION_GAS = 32_000L;
  private static final long ZERO_BYTE_GAS = 4L;
  private static final long NON_ZERO_BYTE_GAS = 16L;
  private static final long ACCESS_LIST_ADDRESS_GAS = 2_400L;
  private static final long ACCESS_LIST_STORAGE_KEY_GAS = 1_900L;

  // Cheapest cost of a state access, used to derive pessimistic I/O upper bounds from gas:
  // a cold SLOAD costs 2100 gas, an SSTORE on a cold slot costs at least 5000 gas.
  private static final long MIN_GAS_PER_STATE_READ = 2_100L;
  private static final long MIN_GAS_PER_STATE_WRITE = 5_000L;
  // Memory expansion cost for n words is 3n + n^2/512, so for large gas g the max number of words
  // is about sqrt(512 * g).
  private static final long MEMORY_QUADRATIC_DIVISOR = 512L;

  private TransactionResourceEstimator() {}

  /**
   * Estimates the resource vector of the given transaction.
   *
   * @param transaction the transaction
   * @return the estimated resource vector
   */
  public static ResourceVector estimate(final Transaction transaction) {
    final Bytes payload = transaction.getPayload();
    final List<AccessListEntry> accessList = transaction.getAccessList().orElse(List.of());
    final int codeDelegations = transaction.codeDelegationListSize();

    // Level 0: plain value transfer
    if (payload.isEmpty()
        && transaction.getTo().isPresent()
        && accessList.isEmpty()
        && codeDelegations == 0) {
      return SIMPLE_TRANSFER;
    }

    // Level 2: CPU and memory always come from the call profile, I/O as well if there is no
    // access list
    ResourceVector estimate = estimateCallProfile(transaction, payload, accessList);

    // Level 1: the access list declares the touched state, use it to estimate the I/O
    if (!accessList.isEmpty()) {
      estimate = withAccessListIo(transaction, estimate, accessList);
    }

    // EIP-7702: every authorization reads and writes the authority account
    if (codeDelegations > 0) {
      estimate = estimate.add(new ResourceVector(0, codeDelegations, codeDelegations, 0));
    }

    return estimate;
  }

  private static ResourceVector estimateCallProfile(
      final Transaction transaction, final Bytes payload, final List<AccessListEntry> accessList) {
    if (transaction.getTo().isPresent() && payload.size() >= SELECTOR_SIZE) {
      final int selector = payload.getInt(0);
      final int arguments = (payload.size() - SELECTOR_SIZE) / ABI_WORD_SIZE;
      final boolean exactAbiLength = (payload.size() - SELECTOR_SIZE) % ABI_WORD_SIZE == 0;
      if (exactAbiLength) {
        if (selector == ERC20_TRANSFER_SELECTOR && arguments == 2) {
          return ERC20_TRANSFER;
        }
        if (selector == ERC20_TRANSFER_FROM_SELECTOR && arguments == 3) {
          return ERC20_TRANSFER_FROM;
        }
        if (selector == ERC20_APPROVE_SELECTOR && arguments == 2) {
          return ERC20_APPROVE;
        }
      }
    }
    return pessimisticEstimate(transaction, payload, accessList);
  }

  private static ResourceVector pessimisticEstimate(
      final Transaction transaction, final Bytes payload, final List<AccessListEntry> accessList) {
    final long intrinsicGas = approximateIntrinsicGas(transaction, payload, accessList);
    final long executionGas = Math.max(0L, transaction.getGasLimit() - intrinsicGas);
    final long creationWrites = transaction.isContractCreation() ? CREATION_EXTRA_WRITES : 0;
    final long payloadWords = ((long) payload.size() + ABI_WORD_SIZE - 1) / ABI_WORD_SIZE;

    return new ResourceVector(
        intrinsicGas + executionGas,
        CALL_BASE_READS + executionGas / MIN_GAS_PER_STATE_READ,
        CALL_BASE_WRITES + creationWrites + executionGas / MIN_GAS_PER_STATE_WRITE,
        payloadWords + maxMemoryWords(executionGas));
  }

  private static ResourceVector withAccessListIo(
      final Transaction transaction,
      final ResourceVector callProfile,
      final List<AccessListEntry> accessList) {
    long addresses = 0;
    long storageKeys = 0;
    for (final AccessListEntry entry : accessList) {
      addresses++;
      storageKeys += entry.storageKeys().size();
    }
    final long creationWrites = transaction.isContractCreation() ? CREATION_EXTRA_WRITES : 0;
    // an access list does not distinguish reads from writes: every declared item is read, and
    // half of the declared storage keys are assumed to be written
    return new ResourceVector(
        callProfile.cpuCost(),
        CALL_BASE_READS + addresses + storageKeys,
        CALL_BASE_WRITES + creationWrites + (storageKeys + 1) / 2,
        callProfile.memoryCost());
  }

  private static long approximateIntrinsicGas(
      final Transaction transaction, final Bytes payload, final List<AccessListEntry> accessList) {
    final long zeroBytes = transaction.getPayloadZeroBytes();
    long gas =
        TX_BASE_GAS + zeroBytes * ZERO_BYTE_GAS + (payload.size() - zeroBytes) * NON_ZERO_BYTE_GAS;
    if (transaction.isContractCreation()) {
      gas += CREATION_GAS;
    }
    for (final AccessListEntry entry : accessList) {
      gas += ACCESS_LIST_ADDRESS_GAS + entry.storageKeys().size() * ACCESS_LIST_STORAGE_KEY_GAS;
    }
    return gas;
  }

  private static long maxMemoryWords(final long executionGas) {
    return (long) Math.sqrt((double) MEMORY_QUADRATIC_DIVISOR * executionGas);
  }
}
