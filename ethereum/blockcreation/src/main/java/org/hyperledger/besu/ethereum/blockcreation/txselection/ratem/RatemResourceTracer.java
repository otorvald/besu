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
import org.hyperledger.besu.datatypes.Log;
import org.hyperledger.besu.datatypes.Transaction;
import org.hyperledger.besu.datatypes.Wei;
import org.hyperledger.besu.ethereum.core.ratem.ResourceVector;
import org.hyperledger.besu.evm.frame.ExceptionalHaltReason;
import org.hyperledger.besu.evm.frame.MessageFrame;
import org.hyperledger.besu.evm.internal.Words;
import org.hyperledger.besu.evm.operation.Operation;
import org.hyperledger.besu.evm.tracing.OperationTracer;
import org.hyperledger.besu.evm.tracing.TraceFrame;
import org.hyperledger.besu.evm.worldstate.WorldView;

import java.util.HashSet;
import java.util.List;
import java.util.Optional;
import java.util.Set;

import org.apache.tuweni.bytes.Bytes;
import org.apache.tuweni.bytes.Bytes32;

/**
 * Operation tracer that measures the resources actually consumed by a transaction while it is
 * executed during block building, and delegates every event to the wrapped tracer.
 *
 * <p>It only runs on the block proposer, validators importing the block never execute it. The
 * measured vector uses the same units as the static estimate:
 *
 * <ul>
 *   <li>CPU: intrinsic gas plus the gas of every operation that is not a state access or a call
 *   <li>I/O read: distinct accounts and storage slots read (sender and recipient included)
 *   <li>I/O write: distinct storage slots written, plus modified accounts, created contracts and
 *       logs
 *   <li>memory: EVM memory words used by every call frame
 * </ul>
 */
public class RatemResourceTracer implements OperationTracer {
  private static final long TX_BASE_GAS = 21_000L;
  private static final int SLOAD = 0x54;
  private static final int SSTORE = 0x55;
  private static final int BALANCE = 0x31;
  private static final int EXTCODESIZE = 0x3b;
  private static final int EXTCODECOPY = 0x3c;
  private static final int EXTCODEHASH = 0x3f;
  private static final int LOG0 = 0xa0;
  private static final int LOG4 = 0xa4;
  private static final int CREATE = 0xf0;
  private static final int CALL = 0xf1;
  private static final int CALLCODE = 0xf2;
  private static final int DELEGATECALL = 0xf4;
  private static final int CREATE2 = 0xf5;
  private static final int STATICCALL = 0xfa;
  private static final int SELFDESTRUCT = 0xff;
  // a created contract writes its account and its code
  private static final long CREATION_WRITES = 2;

  private final OperationTracer delegate;

  private final Set<Address> accountsRead = new HashSet<>();
  private final Set<Address> accountsWritten = new HashSet<>();
  private final Set<StorageSlot> slotsRead = new HashSet<>();
  private final Set<StorageSlot> slotsWritten = new HashSet<>();
  private Transaction currentTransaction;
  private long cpuGas;
  private long otherWrites;
  private long memoryWords;

  public RatemResourceTracer(final OperationTracer delegate) {
    this.delegate = delegate;
  }

  /**
   * Returns the resources measured for the given transaction, if it is the last one executed with
   * this tracer.
   *
   * @param transaction the transaction
   * @return the measured resources, empty if the execution of the transaction was not traced
   */
  public Optional<ResourceVector> measuredResources(final Transaction transaction) {
    if (currentTransaction == null || !currentTransaction.getHash().equals(transaction.getHash())) {
      return Optional.empty();
    }
    return Optional.of(
        new ResourceVector(
            cpuGas,
            accountsRead.size() + slotsRead.size(),
            accountsWritten.size() + slotsWritten.size() + otherWrites,
            memoryWords));
  }

  @Override
  public void traceStartTransaction(final WorldView worldView, final Transaction transaction) {
    accountsRead.clear();
    accountsWritten.clear();
    slotsRead.clear();
    slotsWritten.clear();
    currentTransaction = transaction;
    cpuGas = TX_BASE_GAS;
    otherWrites = 0;
    memoryWords = 0;
    // the sender pays the fee and increments its nonce
    accountsRead.add(transaction.getSender());
    accountsWritten.add(transaction.getSender());
    transaction
        .getTo()
        .ifPresentOrElse(
            to -> {
              accountsRead.add(to);
              accountsWritten.add(to);
            },
            () -> otherWrites += CREATION_WRITES);
    delegate.traceStartTransaction(worldView, transaction);
  }

  @Override
  public void tracePreExecution(final MessageFrame frame) {
    final int opcode = frame.getCurrentOperation().getOpcode();
    switch (opcode) {
      case SLOAD -> slotsRead.add(new StorageSlot(frame.getRecipientAddress(), storageKey(frame)));
      case SSTORE ->
          slotsWritten.add(new StorageSlot(frame.getRecipientAddress(), storageKey(frame)));
      case BALANCE, EXTCODESIZE, EXTCODECOPY, EXTCODEHASH ->
          accountsRead.add(Words.toAddress(frame.getStackItem(0)));
      case CALL, CALLCODE -> {
        final Address target = Words.toAddress(frame.getStackItem(1));
        accountsRead.add(target);
        if (!frame.getStackItem(2).isZero()) {
          accountsWritten.add(target);
        }
      }
      case DELEGATECALL, STATICCALL -> accountsRead.add(Words.toAddress(frame.getStackItem(1)));
      case CREATE, CREATE2 -> otherWrites += CREATION_WRITES;
      case SELFDESTRUCT -> accountsWritten.add(frame.getRecipientAddress());
      default -> {
        if (opcode >= LOG0 && opcode <= LOG4) {
          otherWrites++;
        }
      }
    }
    delegate.tracePreExecution(frame);
  }

  @Override
  public void tracePostExecution(
      final MessageFrame frame, final Operation.OperationResult operationResult) {
    if (isComputation(frame.getCurrentOperation().getOpcode())) {
      cpuGas += Math.max(0L, operationResult.getGasCost());
    }
    delegate.tracePostExecution(frame, operationResult);
  }

  @Override
  public void tracePrecompileCall(
      final MessageFrame frame, final long gasRequirement, final Bytes output) {
    cpuGas += gasRequirement;
    delegate.tracePrecompileCall(frame, gasRequirement, output);
  }

  @Override
  public void traceContextExit(final MessageFrame frame) {
    memoryWords += frame.memoryWordSize();
    delegate.traceContextExit(frame);
  }

  @Override
  public void traceContextEnter(final MessageFrame frame) {
    delegate.traceContextEnter(frame);
  }

  @Override
  public void traceContextReEnter(final MessageFrame frame) {
    delegate.traceContextReEnter(frame);
  }

  @Override
  public void traceAccountCreationResult(
      final MessageFrame frame, final Optional<ExceptionalHaltReason> haltReason) {
    delegate.traceAccountCreationResult(frame, haltReason);
  }

  @Override
  public void tracePrepareTransaction(final WorldView worldView, final Transaction transaction) {
    delegate.tracePrepareTransaction(worldView, transaction);
  }

  @Override
  public void traceBeforeRewardTransaction(
      final WorldView worldView, final Transaction tx, final Wei miningReward) {
    delegate.traceBeforeRewardTransaction(worldView, tx, miningReward);
  }

  @Override
  public void traceEndTransaction(
      final WorldView worldView,
      final Transaction tx,
      final boolean status,
      final Bytes output,
      final List<Log> logs,
      final long gasUsed,
      final Set<Address> selfDestructs,
      final long timeNs) {
    delegate.traceEndTransaction(
        worldView, tx, status, output, logs, gasUsed, selfDestructs, timeNs);
  }

  @Override
  public boolean isExtendedTracing() {
    return delegate.isExtendedTracing();
  }

  @Override
  public List<TraceFrame> getTraceFrames() {
    return delegate.getTraceFrames();
  }

  private static boolean isComputation(final int opcode) {
    return switch (opcode) {
      case SLOAD, SSTORE, BALANCE, EXTCODESIZE, EXTCODECOPY, EXTCODEHASH -> false;
      // the cost of calls and creations includes the gas forwarded to the child frame, whose
      // operations are traced on their own
      case CALL, CALLCODE, DELEGATECALL, STATICCALL, CREATE, CREATE2, SELFDESTRUCT -> false;
      default -> opcode < LOG0 || opcode > LOG4;
    };
  }

  private static Bytes32 storageKey(final MessageFrame frame) {
    // normalized to 32 bytes, and copied since stack items can be reused by the EVM
    return Bytes32.leftPad(frame.getStackItem(0)).copy();
  }

  private record StorageSlot(Address address, Bytes32 key) {}
}
