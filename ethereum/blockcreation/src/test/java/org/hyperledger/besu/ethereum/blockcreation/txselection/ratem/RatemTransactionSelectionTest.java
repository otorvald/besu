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
import static org.mockito.ArgumentMatchers.any;
import static org.mockito.ArgumentMatchers.anyLong;
import static org.mockito.Mockito.doAnswer;
import static org.mockito.Mockito.mock;
import static org.mockito.Mockito.when;

import org.hyperledger.besu.config.GenesisConfig;
import org.hyperledger.besu.crypto.KeyPair;
import org.hyperledger.besu.crypto.SignatureAlgorithmFactory;
import org.hyperledger.besu.datatypes.Address;
import org.hyperledger.besu.datatypes.Hash;
import org.hyperledger.besu.datatypes.Wei;
import org.hyperledger.besu.ethereum.blockcreation.txselection.BlockTransactionSelector;
import org.hyperledger.besu.ethereum.blockcreation.txselection.TransactionSelectionResults;
import org.hyperledger.besu.ethereum.chain.BadBlockManager;
import org.hyperledger.besu.ethereum.chain.DefaultBlockchain;
import org.hyperledger.besu.ethereum.chain.GenesisState;
import org.hyperledger.besu.ethereum.chain.MutableBlockchain;
import org.hyperledger.besu.ethereum.core.BlockHeaderBuilder;
import org.hyperledger.besu.ethereum.core.Difficulty;
import org.hyperledger.besu.ethereum.core.ImmutableMiningConfiguration;
import org.hyperledger.besu.ethereum.core.ImmutableMiningConfiguration.MutableInitValues;
import org.hyperledger.besu.ethereum.core.InMemoryKeyValueStorageProvider;
import org.hyperledger.besu.ethereum.core.MiningConfiguration;
import org.hyperledger.besu.ethereum.core.ProcessableBlockHeader;
import org.hyperledger.besu.ethereum.core.Transaction;
import org.hyperledger.besu.ethereum.core.ratem.RatemConfiguration;
import org.hyperledger.besu.ethereum.core.ratem.RatemTimeModel;
import org.hyperledger.besu.ethereum.core.ratem.ResourceVector;
import org.hyperledger.besu.ethereum.eth.manager.EthScheduler;
import org.hyperledger.besu.ethereum.eth.transactions.PendingTransaction;
import org.hyperledger.besu.ethereum.eth.transactions.PendingTransactions.PendingTransactionsSelector;
import org.hyperledger.besu.ethereum.eth.transactions.TransactionPool;
import org.hyperledger.besu.ethereum.mainnet.BalConfiguration;
import org.hyperledger.besu.ethereum.mainnet.MainnetBlockHeaderFunctions;
import org.hyperledger.besu.ethereum.mainnet.MainnetTransactionProcessor;
import org.hyperledger.besu.ethereum.mainnet.ProtocolSchedule;
import org.hyperledger.besu.ethereum.mainnet.ProtocolScheduleBuilder;
import org.hyperledger.besu.ethereum.mainnet.ProtocolSpecAdapters;
import org.hyperledger.besu.ethereum.mainnet.ValidationResult;
import org.hyperledger.besu.ethereum.processing.TransactionProcessingResult;
import org.hyperledger.besu.ethereum.storage.keyvalue.KeyValueStoragePrefixedKeyBlockchainStorage;
import org.hyperledger.besu.ethereum.storage.keyvalue.VariablesKeyValueStorage;
import org.hyperledger.besu.ethereum.trie.pathbased.common.code.PathBasedCodeCache;
import org.hyperledger.besu.evm.internal.EvmConfiguration;
import org.hyperledger.besu.metrics.noop.NoOpMetricsSystem;
import org.hyperledger.besu.plugin.services.txselection.SelectorsStateManager;
import org.hyperledger.besu.plugin.services.worldstate.MutableWorldState;
import org.hyperledger.besu.services.kvstore.InMemoryKeyValueStorage;

import java.math.BigInteger;
import java.time.Clock;
import java.time.Instant;
import java.time.ZoneOffset;
import java.util.ArrayList;
import java.util.List;
import java.util.Optional;
import java.util.concurrent.CompletableFuture;
import java.util.function.Function;

import org.apache.tuweni.bytes.Bytes;
import org.apache.tuweni.bytes.Bytes32;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.Test;

/**
 * Block building tests of the RATEM resource-aware transaction selection. The transaction pool is
 * mocked to control the candidates and how long they waited in the pool, everything else (the
 * selectors chain, the fee market, the receipts) is real.
 */
public class RatemTransactionSelectionTest {
  private static final BigInteger CHAIN_ID = BigInteger.valueOf(42L);
  private static final long NOW = 1_700_000_000_000L;
  private static final long BLOCK_GAS_LIMIT = 30_000_000L;
  private static final long HEAVY_TX_GAS_LIMIT = 500_000L;
  // unknown method selector, so the estimator applies the pessimistic profile
  private static final Bytes HEAVY_TX_PAYLOAD =
      Bytes.concatenate(Bytes.fromHexString("0x12345678"), Bytes32.leftPad(Bytes.of(1)));

  private MutableBlockchain blockchain;
  private MutableWorldState worldState;
  private ProtocolSchedule protocolSchedule;
  private MainnetTransactionProcessor transactionProcessor;
  private EthScheduler ethScheduler;
  private int nextKeySeed = 1;

  @BeforeEach
  public void setup() {
    final GenesisConfig genesisConfig =
        GenesisConfig.fromResource("/block-transaction-selector/london-genesis.json");
    protocolSchedule =
        new ProtocolScheduleBuilder(
                genesisConfig.getConfigOptions(),
                Optional.of(CHAIN_ID),
                ProtocolSpecAdapters.create(0, Function.identity()),
                false,
                EvmConfiguration.DEFAULT,
                MiningConfiguration.MINING_DISABLED,
                new BadBlockManager(),
                false,
                BalConfiguration.DEFAULT,
                new NoOpMetricsSystem())
            .createProtocolSchedule();

    blockchain =
        DefaultBlockchain.createMutable(
            GenesisState.fromConfig(genesisConfig, protocolSchedule, new PathBasedCodeCache())
                .getBlock(),
            new KeyValueStoragePrefixedKeyBlockchainStorage(
                new InMemoryKeyValueStorage(),
                new VariablesKeyValueStorage(new InMemoryKeyValueStorage()),
                new MainnetBlockHeaderFunctions(),
                false),
            new NoOpMetricsSystem(),
            0);
    worldState = InMemoryKeyValueStorageProvider.createInMemoryWorldState();

    // every tx executes successfully using all its gas limit
    transactionProcessor = mock(MainnetTransactionProcessor.class);
    when(transactionProcessor.processTransaction(
            any(), any(), any(), any(), any(), any(), any(), any(), any()))
        .thenAnswer(
            invocation -> {
              final Transaction tx = invocation.getArgument(2);
              return TransactionProcessingResult.successful(
                  new ArrayList<>(),
                  tx.getGasLimit(),
                  0,
                  Bytes.EMPTY,
                  Optional.empty(),
                  ValidationResult.valid());
            });

    ethScheduler = mock(EthScheduler.class);
    when(ethScheduler.scheduleBlockCreationTask(anyLong(), any(Runnable.class)))
        .thenAnswer(invocation -> CompletableFuture.runAsync(invocation.getArgument(1)));
  }

  @Test
  public void ioWriteBudgetLimitsHeavyTransactionsAndFillsTheBlockWithTransfers() {
    final List<PendingTransaction> heavyTxs = new ArrayList<>();
    for (int i = 0; i < 10; i++) {
      heavyTxs.add(pending(heavyTransaction(Wei.of(101)), NOW));
    }
    final List<PendingTransaction> transfers = new ArrayList<>();
    for (int i = 0; i < 20; i++) {
      transfers.add(pending(transfer(Wei.of(3)), NOW));
    }
    final long heavyWrites = heavyTxs.getFirst().getResourceVector().ioWriteCost();
    final long transferWrites = transfers.getFirst().getResourceVector().ioWriteCost();
    // room for exactly 3 heavy txs plus all the transfers, but not for a 4th heavy tx
    final long ioWriteBudget = 3 * heavyWrites + 20 * transferWrites;
    assertThat(ioWriteBudget).isLessThan(4 * heavyWrites);

    final List<PendingTransaction> candidates = new ArrayList<>(heavyTxs);
    candidates.addAll(transfers);
    final TransactionSelectionResults results =
        selectWithRatem(
            candidates,
            budgetWithIoWrite(ioWriteBudget),
            RatemConfiguration.DEFAULT_AGING_FACTOR_ALPHA,
            RatemConfiguration.DEFAULT_MAX_SKIPPED_TRANSACTIONS);

    final List<Transaction> heavy = transactionsOf(heavyTxs);
    final List<Transaction> light = transactionsOf(transfers);
    assertThat(results.getSelectedTransactions()).filteredOn(heavy::contains).hasSize(3);
    assertThat(results.getSelectedTransactions())
        .filteredOn(light::contains)
        .containsExactlyInAnyOrderElementsOf(light);
    // the heavy txs, having a higher fee, are evaluated first
    assertThat(results.getSelectedTransactions().subList(0, 3)).allMatch(heavy::contains);

    assertThat(results.getNotSelectedTransactions()).hasSize(7);
    assertThat(results.getNotSelectedTransactions())
        .allSatisfy(
            (tx, result) -> {
              assertThat(heavy).contains(tx);
              assertThat(result).isEqualTo(RatemSelectionResult.RESOURCE_BUDGET_EXCEEDED);
              // deferred txs must stay in the pool, untouched
              assertThat(result.discard()).isFalse();
              assertThat(result.penalize()).isFalse();
            });
  }

  @Test
  public void withRatemDisabledAllTransactionsAreSelectedAsInVanilla() {
    final List<PendingTransaction> candidates = new ArrayList<>();
    for (int i = 0; i < 10; i++) {
      candidates.add(pending(heavyTransaction(Wei.of(101)), NOW));
    }
    for (int i = 0; i < 20; i++) {
      candidates.add(pending(transfer(Wei.of(3)), NOW));
    }

    final TransactionSelectionResults results =
        createSelector(candidates, Optional.empty()).buildTransactionListForBlock();

    assertThat(results.getSelectedTransactions())
        .containsExactlyElementsOf(transactionsOf(candidates));
    assertThat(results.getNotSelectedTransactions()).isEmpty();
  }

  @Test
  public void agingLetsAnOldLowFeeTransactionOvertakeANewHighFeeOne() {
    // both txs have the same resource profile, and the budget only fits one of them
    final PendingTransaction oldLowFee = pending(heavyTransaction(Wei.of(3)), NOW - 60_000);
    final PendingTransaction newHighFee = pending(heavyTransaction(Wei.of(11)), NOW);
    final ResourceVector budget = budgetWithIoWrite(oldLowFee.getResourceVector().ioWriteCost());

    final TransactionSelectionResults withAging =
        selectWithRatem(
            List.of(newHighFee, oldLowFee),
            budget,
            RatemConfiguration.DEFAULT_AGING_FACTOR_ALPHA,
            RatemConfiguration.DEFAULT_MAX_SKIPPED_TRANSACTIONS);

    assertThat(
            RatemCandidateOrdering.agingMultiplier(
                oldLowFee.getAddedAt(), NOW, ratemConfiguration(budget, 0.15, 256)))
        .isGreaterThanOrEqualTo(RatemCandidateOrdering.AGING_BOOST_THRESHOLD);
    assertThat(withAging.getSelectedTransactions()).containsExactly(oldLowFee.getTransaction());
    assertThat(withAging.getNotSelectedTransactions())
        .containsOnlyKeys(newHighFee.getTransaction());
    assertThat(withAging.getNotSelectedTransactions().get(newHighFee.getTransaction()).discard())
        .isFalse();

    // without aging the fee market decides
    final TransactionSelectionResults withoutAging =
        selectWithRatem(
            List.of(newHighFee, oldLowFee),
            budget,
            0.0,
            RatemConfiguration.DEFAULT_MAX_SKIPPED_TRANSACTIONS);

    assertThat(withoutAging.getSelectedTransactions()).containsExactly(newHighFee.getTransaction());
  }

  @Test
  public void transactionLargerThanTheWholeBudgetIsOnlySelectedInAnEmptyBlock() {
    final PendingTransaction first = pending(heavyTransaction(Wei.of(11)), NOW);
    final PendingTransaction second = pending(heavyTransaction(Wei.of(7)), NOW);
    final ResourceVector budget = budgetWithIoWrite(first.getResourceVector().ioWriteCost() / 2);

    final TransactionSelectionResults results =
        selectWithRatem(
            List.of(first, second),
            budget,
            RatemConfiguration.DEFAULT_AGING_FACTOR_ALPHA,
            RatemConfiguration.DEFAULT_MAX_SKIPPED_TRANSACTIONS);

    assertThat(results.getSelectedTransactions()).containsExactly(first.getTransaction());
    assertThat(results.getNotSelectedTransactions()).containsOnlyKeys(second.getTransaction());
  }

  @Test
  public void selectionStopsAfterMaxConsecutiveDeferredTransactions() {
    final List<PendingTransaction> heavyTxs = new ArrayList<>();
    for (int i = 0; i < 6; i++) {
      heavyTxs.add(pending(heavyTransaction(Wei.of(101 - i)), NOW));
    }
    final PendingTransaction transfer = pending(transfer(Wei.of(3)), NOW);
    final long heavyWrites = heavyTxs.getFirst().getResourceVector().ioWriteCost();

    final List<PendingTransaction> candidates = new ArrayList<>(heavyTxs);
    candidates.add(transfer);
    final TransactionSelectionResults results =
        selectWithRatem(
            candidates,
            budgetWithIoWrite(heavyWrites + heavyWrites / 2),
            RatemConfiguration.DEFAULT_AGING_FACTOR_ALPHA,
            3);

    // 1 heavy tx selected, then 3 deferred in a row stop the selection before the transfer
    assertThat(results.getSelectedTransactions())
        .containsExactly(heavyTxs.getFirst().getTransaction());
    assertThat(results.getNotSelectedTransactions()).hasSize(3);
    assertThat(results.getNotSelectedTransactions())
        .containsValue(RatemSelectionResult.MAX_SKIPPED_REACHED);
    assertThat(results.getNotSelectedTransactions()).doesNotContainKey(transfer.getTransaction());
  }

  @Test
  public void selectionStopsWhenNotEvenATransferFitsTheRemainingBudget() {
    final PendingTransaction heavy = pending(heavyTransaction(Wei.of(101)), NOW);
    final PendingTransaction secondHeavy = pending(heavyTransaction(Wei.of(51)), NOW);
    final PendingTransaction transfer = pending(transfer(Wei.of(3)), NOW);

    final TransactionSelectionResults results =
        selectWithRatem(
            List.of(heavy, secondHeavy, transfer),
            budgetWithIoWrite(heavy.getResourceVector().ioWriteCost() + 1),
            RatemConfiguration.DEFAULT_AGING_FACTOR_ALPHA,
            RatemConfiguration.DEFAULT_MAX_SKIPPED_TRANSACTIONS);

    assertThat(results.getSelectedTransactions()).containsExactly(heavy.getTransaction());
    assertThat(results.getNotSelectedTransactions())
        .containsOnlyKeys(secondHeavy.getTransaction())
        .containsValue(RatemSelectionResult.BLOCK_RESOURCES_FULL);
  }

  @Test
  public void calibratedTimeBudgetLimitsBlockByEstimatedExecutionTimeAndDefersHeavyTxs() {
    final PendingTransaction heavy1 = pending(heavyTransaction(Wei.of(100)), NOW);
    final PendingTransaction heavy2 = pending(heavyTransaction(Wei.of(90)), NOW);
    final PendingTransaction transfer = pending(transfer(Wei.of(5)), NOW);

    final long heavyWrites = heavy1.getResourceVector().ioWriteCost();
    // 1 ms per write: one heavy tx takes heavyWrites ms; budget allows 1 heavy + transfer, not 2 heavy
    final RatemTimeModel model =
        new RatemTimeModel(0.0, 0.0, 1_000_000.0, 0.0, 0.0, heavyWrites + 5);
    final RatemConfiguration config =
        RatemConfiguration.calibrated(
            RatemConfiguration.DEFAULT_BLOCK_BUDGET,
            RatemConfiguration.DEFAULT_AGING_FACTOR_ALPHA,
            RatemConfiguration.DEFAULT_MAX_SKIPPED_TRANSACTIONS,
            model,
            Optional.empty());
    final RatemContext ratemContext =
        new RatemContext(
            config,
            new RatemMetrics(new NoOpMetricsSystem()),
            Clock.fixed(Instant.ofEpochMilli(NOW), ZoneOffset.UTC));

    final TransactionSelectionResults results =
        createSelector(List.of(heavy1, heavy2, transfer), Optional.of(ratemContext))
            .buildTransactionListForBlock();

    assertThat(results.getSelectedTransactions())
        .containsExactlyInAnyOrder(heavy1.getTransaction(), transfer.getTransaction());
    assertThat(results.getNotSelectedTransactions()).containsOnlyKeys(heavy2.getTransaction());
    assertThat(results.getNotSelectedTransactions().get(heavy2.getTransaction()).discard())
        .isFalse();
  }

  @Test
  public void calibratedTimeBudgetAllowsOversizedTransactionOnlyWhenBlockIsEmpty() {
    final PendingTransaction first = pending(heavyTransaction(Wei.of(11)), NOW);
    final PendingTransaction second = pending(heavyTransaction(Wei.of(7)), NOW);
    final long heavyWrites = first.getResourceVector().ioWriteCost();
    final RatemTimeModel model =
        new RatemTimeModel(0.0, 0.0, 1_000_000.0, 0.0, 0.0, Math.max(1, heavyWrites / 2));
    final RatemConfiguration config =
        RatemConfiguration.calibrated(
            RatemConfiguration.DEFAULT_BLOCK_BUDGET,
            RatemConfiguration.DEFAULT_AGING_FACTOR_ALPHA,
            RatemConfiguration.DEFAULT_MAX_SKIPPED_TRANSACTIONS,
            model,
            Optional.empty());
    final RatemContext ratemContext =
        new RatemContext(
            config,
            new RatemMetrics(new NoOpMetricsSystem()),
            Clock.fixed(Instant.ofEpochMilli(NOW), ZoneOffset.UTC));

    final TransactionSelectionResults results =
        createSelector(List.of(first, second), Optional.of(ratemContext))
            .buildTransactionListForBlock();

    assertThat(results.getSelectedTransactions()).containsExactly(first.getTransaction());
    assertThat(results.getNotSelectedTransactions()).containsOnlyKeys(second.getTransaction());
  }

  @Test
  public void measureOnlyModePreservesExactVanillaSelectionOrderAndIncludesAllCandidates() {
    final PendingTransaction heavy = pending(heavyTransaction(Wei.of(100)), NOW);
    final PendingTransaction transfer = pending(transfer(Wei.of(5)), NOW);
    final List<PendingTransaction> candidates = List.of(heavy, transfer);

    final TransactionSelectionResults vanilla =
        createSelector(candidates, Optional.empty()).buildTransactionListForBlock();

    final RatemContext measureOnlyContext =
        new RatemContext(
            RatemConfiguration.MEASURE_ONLY,
            new RatemMetrics(new NoOpMetricsSystem()),
            Clock.fixed(Instant.ofEpochMilli(NOW), ZoneOffset.UTC));
    final TransactionSelectionResults measureOnly =
        createSelector(candidates, Optional.of(measureOnlyContext)).buildTransactionListForBlock();

    assertThat(measureOnly.getSelectedTransactions())
        .containsExactlyElementsOf(vanilla.getSelectedTransactions());
    assertThat(measureOnly.getNotSelectedTransactions()).isEmpty();
  }

  private TransactionSelectionResults selectWithRatem(
      final List<PendingTransaction> candidates,
      final ResourceVector budget,
      final double agingAlpha,
      final int maxSkipped) {
    final RatemContext ratemContext =
        new RatemContext(
            ratemConfiguration(budget, agingAlpha, maxSkipped),
            new RatemMetrics(new NoOpMetricsSystem()),
            Clock.fixed(Instant.ofEpochMilli(NOW), ZoneOffset.UTC));
    return createSelector(candidates, Optional.of(ratemContext)).buildTransactionListForBlock();
  }

  private static RatemConfiguration ratemConfiguration(
      final ResourceVector budget, final double agingAlpha, final int maxSkipped) {
    return RatemConfiguration.enabled(budget, agingAlpha, maxSkipped);
  }

  private BlockTransactionSelector createSelector(
      final List<PendingTransaction> candidates, final Optional<RatemContext> ratemContext) {
    final TransactionPool transactionPool = mock(TransactionPool.class);
    doAnswer(
            invocation -> {
              final PendingTransactionsSelector selector = invocation.getArgument(0);
              selector.evaluatePendingTransactions(candidates);
              return null;
            })
        .when(transactionPool)
        .selectTransactions(any());

    final ProcessableBlockHeader blockHeader =
        BlockHeaderBuilder.create()
            .parentHash(Hash.EMPTY)
            .coinbase(Address.fromHexString(String.format("%020x", 1)))
            .difficulty(Difficulty.ONE)
            .number(1)
            .gasLimit(BLOCK_GAS_LIMIT)
            .timestamp(NOW / 1000)
            .baseFee(Wei.ONE)
            .buildProcessableBlockHeader();
    final MiningConfiguration miningConfiguration =
        ImmutableMiningConfiguration.builder()
            .mutableInitValues(
                MutableInitValues.builder()
                    .minTransactionGasPrice(Wei.ZERO)
                    .minPriorityFeePerGas(Wei.ZERO)
                    .build())
            .build();
    final SelectorsStateManager selectorsStateManager = new SelectorsStateManager();

    return new BlockTransactionSelector(
        miningConfiguration,
        transactionProcessor,
        blockchain,
        worldState,
        transactionPool,
        blockHeader,
        protocolSchedule.getByBlockHeader(blockHeader).getTransactionReceiptFactory(),
        Address.fromHexString(String.format("%020x", 1)),
        Wei.ZERO,
        protocolSchedule.getByBlockHeader(blockchain.getChainHeadHeader()),
        miningConfiguration
            .getTransactionSelectionService()
            .createPluginTransactionSelector(blockHeader, selectorsStateManager),
        ethScheduler,
        selectorsStateManager,
        Optional.empty(),
        ratemContext);
  }

  private static ResourceVector budgetWithIoWrite(final long ioWrite) {
    final ResourceVector defaults = RatemConfiguration.DEFAULT_BLOCK_BUDGET;
    return new ResourceVector(
        defaults.cpuCost(), defaults.ioReadCost(), ioWrite, defaults.memoryCost());
  }

  private static PendingTransaction pending(final Transaction tx, final long addedAt) {
    return PendingTransaction.newPendingTransaction(tx, false, false, (byte) 0, addedAt);
  }

  private static List<Transaction> transactionsOf(final List<PendingTransaction> pendingTxs) {
    return pendingTxs.stream().map(PendingTransaction::getTransaction).toList();
  }

  private Transaction heavyTransaction(final Wei gasPrice) {
    return transaction(gasPrice, HEAVY_TX_GAS_LIMIT, HEAVY_TX_PAYLOAD);
  }

  private Transaction transfer(final Wei gasPrice) {
    return transaction(gasPrice, 21_000L, Bytes.EMPTY);
  }

  // every tx has its own sender, so there are no nonce dependencies between them
  private Transaction transaction(final Wei gasPrice, final long gasLimit, final Bytes payload) {
    final var signatureAlgorithm = SignatureAlgorithmFactory.getInstance();
    final var privateKey = signatureAlgorithm.createPrivateKey(BigInteger.valueOf(nextKeySeed++));
    final var keyPair = new KeyPair(privateKey, signatureAlgorithm.createPublicKey(privateKey));
    final Address sender =
        Address.extract(
            Bytes32.wrap(Hash.hash(keyPair.getPublicKey().getEncodedBytes()).getBytes()));
    return Transaction.builder()
        .gasLimit(gasLimit)
        .gasPrice(gasPrice)
        .nonce(0)
        .payload(payload)
        .to(Address.ID)
        .value(Wei.ZERO)
        .sender(sender)
        .chainId(CHAIN_ID)
        .guessType()
        .signAndBuild(keyPair);
  }
}
