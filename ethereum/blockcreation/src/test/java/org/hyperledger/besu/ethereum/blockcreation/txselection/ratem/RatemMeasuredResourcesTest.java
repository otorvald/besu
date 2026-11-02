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
import org.hyperledger.besu.ethereum.core.ratem.ResourceVector;
import org.hyperledger.besu.ethereum.eth.manager.EthScheduler;
import org.hyperledger.besu.ethereum.eth.transactions.PendingTransaction;
import org.hyperledger.besu.ethereum.eth.transactions.PendingTransactions.PendingTransactionsSelector;
import org.hyperledger.besu.ethereum.eth.transactions.TransactionPool;
import org.hyperledger.besu.ethereum.eth.transactions.ratem.TransactionResourceEstimator;
import org.hyperledger.besu.ethereum.mainnet.BalConfiguration;
import org.hyperledger.besu.ethereum.mainnet.MainnetBlockHeaderFunctions;
import org.hyperledger.besu.ethereum.mainnet.ProtocolSchedule;
import org.hyperledger.besu.ethereum.mainnet.ProtocolScheduleBuilder;
import org.hyperledger.besu.ethereum.mainnet.ProtocolSpecAdapters;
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
 * RATEM block building with real EVM execution: the resources accumulated in the block budget are
 * the ones measured by {@link RatemResourceTracer}, and the measured profiles are learned.
 */
public class RatemMeasuredResourcesTest {
  private static final BigInteger CHAIN_ID = BigInteger.valueOf(42L);
  private static final long NOW = 1_700_000_000_000L;
  private static final Address WRITER =
      Address.fromHexString("0x00000000000000000000000000000000000ca11e");
  // fallback(): n = abi.decode(msg.data); writes n fresh slots, updates a counter, emits one log
  // (solc 0.8.20, evm version london)
  private static final Bytes WRITER_CODE =
      Bytes.fromHexString(
          "608060405234801561001057600080fd5b50600080368101906100229190610109565b9050600080"
              + "54905060005b8281101561008257600181836100439190610165565b61004d9190610165565b6001"
              + "6000838561005d9190610165565b815260200190815260200160002081905550808061007a906101"
              + "99565b91505061002d565b50818161008f9190610165565b6000819055507fbba19da8d116838213"
              + "738bba933a0b950d375f39821adab661418376b93ac149826040516100c491906101f0565b604051"
              + "80910390a1005b600080fd5b6000819050919050565b6100e6816100d3565b81146100f157600080"
              + "fd5b50565b600081359050610103816100dd565b92915050565b60006020828403121561011f5761"
              + "011e6100ce565b5b600061012d848285016100f4565b91505092915050565b7f4e487b7100000000"
              + "000000000000000000000000000000000000000000000000600052601160045260246000fd5b6000"
              + "610170826100d3565b915061017b836100d3565b9250828201905080821115610193576101926101"
              + "36565b5b92915050565b60006101a4826100d3565b91507fffffffffffffffffffffffffffffffff"
              + "ffffffffffffffffffffffffffffffff82036101d6576101d5610136565b5b600182019050919050"
              + "565b6101ea816100d3565b82525050565b600060208201905061020560008301846101e1565b9291"
              + "505056fea2646970667358221220239880291333b6cee63371ce60a1ccb4dd5d4d4e0b44f86c231e"
              + "18018acdb9f064736f6c63430008140033");
  private static final long WRITER_GAS_LIMIT = 400_000L;

  private MutableBlockchain blockchain;
  private MutableWorldState worldState;
  private ProtocolSchedule protocolSchedule;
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
    final var updater = worldState.updater();
    updater.createAccount(WRITER).setCode(WRITER_CODE);
    updater.commit();

    ethScheduler = mock(EthScheduler.class);
    when(ethScheduler.scheduleBlockCreationTask(anyLong(), any(Runnable.class)))
        .thenAnswer(invocation -> CompletableFuture.runAsync(invocation.getArgument(1)));
  }

  @Test
  public void plainTransfersAreNotProfiled() {
    final Transaction transfer = transaction(Address.fromHexString("0xdead"), Bytes.EMPTY, 21_000);
    final RatemContext ratemContext = ratemContext(RatemConfiguration.DEFAULT_BLOCK_BUDGET);

    final TransactionSelectionResults results =
        createSelector(List.of(pending(transfer)), ratemContext).buildTransactionListForBlock();

    assertThat(results.getSelectedTransactions()).containsExactly(transfer);
    // transfers are not profiled, their static estimate is exact
    assertThat(ratemContext.profiles().estimate(transfer))
        .isEqualTo(TransactionResourceEstimator.SIMPLE_TRANSFER);
  }

  @Test
  public void measuredResourcesOfAContractCallAreLearned() {
    final Transaction writeTen = writer(10);
    final RatemContext ratemContext = ratemContext(RatemConfiguration.DEFAULT_BLOCK_BUDGET);

    final TransactionSelectionResults results =
        createSelector(List.of(pending(writeTen)), ratemContext).buildTransactionListForBlock();

    assertThat(results.getSelectedTransactions()).containsExactly(writeTen);
    final ResourceVector learned = ratemContext.profiles().estimate(writeTen);
    // reads: sender, contract, counter slot
    assertThat(learned.ioReadCost()).isEqualTo(3);
    // writes: sender, contract, 10 slots, counter slot, 1 log
    assertThat(learned.ioWriteCost()).isEqualTo(14);
    assertThat(learned.memoryCost()).isPositive();
    assertThat(learned.cpuCost()).isGreaterThan(21_000L).isLessThan(WRITER_GAS_LIMIT);
    // the static estimate, derived from the gas limit, is far more pessimistic
    assertThat(TransactionResourceEstimator.estimate(writeTen).ioWriteCost())
        .isGreaterThan(5 * learned.ioWriteCost());
  }

  @Test
  public void blockBudgetIsFilledWithTheMeasuredResources() {
    final List<PendingTransaction> candidates = new ArrayList<>();
    for (int i = 0; i < 8; i++) {
      candidates.add(pending(writer(10)));
    }
    // room for exactly 5 writers by their measured 14 writes, while their static estimate
    // (about 75 writes each) would only allow the first one
    final ResourceVector budget = budgetWithIoWrite(5 * 14);
    final RatemContext ratemContext = ratemContext(budget);

    final TransactionSelectionResults results =
        createSelector(candidates, ratemContext).buildTransactionListForBlock();

    assertThat(results.getSelectedTransactions()).hasSize(5);
    assertThat(results.getNotSelectedTransactions())
        .containsValue(RatemSelectionResult.BLOCK_RESOURCES_FULL)
        .allSatisfy((tx, result) -> assertThat(result.discard()).isFalse());
  }

  @Test
  public void measuredResourcesAreAHardLimitWhenTheEstimateIsTooOptimistic() {
    final RatemContext ratemContext = ratemContext(budgetWithIoWrite(20));
    // teach a wrong, too optimistic profile for the writer method
    ratemContext.profiles().learn(writer(1), new ResourceVector(21_000, 1, 1, 0));
    final Transaction first = writer(10);
    final Transaction second = writer(10);

    final TransactionSelectionResults results =
        createSelector(List.of(pending(first), pending(second)), ratemContext)
            .buildTransactionListForBlock();

    // the second tx passes the pre-check with the (still smoothed) wrong profile, but its measured
    // 14 writes exceed the remaining 20 - 14
    assertThat(results.getSelectedTransactions()).containsExactly(first);
    assertThat(results.getNotSelectedTransactions()).containsOnlyKeys(second);
    assertThat(results.getNotSelectedTransactions().get(second).discard()).isFalse();
  }

  private RatemContext ratemContext(final ResourceVector budget) {
    return new RatemContext(
        RatemConfiguration.enabled(budget, RatemConfiguration.DEFAULT_AGING_FACTOR_ALPHA, 256),
        new RatemMetrics(new NoOpMetricsSystem()),
        Clock.fixed(Instant.ofEpochMilli(NOW), ZoneOffset.UTC));
  }

  private static ResourceVector budgetWithIoWrite(final long ioWrite) {
    final ResourceVector defaults = RatemConfiguration.DEFAULT_BLOCK_BUDGET;
    return new ResourceVector(
        defaults.cpuCost(), defaults.ioReadCost(), ioWrite, defaults.memoryCost());
  }

  private BlockTransactionSelector createSelector(
      final List<PendingTransaction> candidates, final RatemContext ratemContext) {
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
            .parentHash(blockchain.getChainHeadHash())
            .coinbase(Address.fromHexString(String.format("%020x", 1)))
            .difficulty(Difficulty.ONE)
            .number(1)
            .gasLimit(30_000_000L)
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
    final var protocolSpec = protocolSchedule.getByBlockHeader(blockHeader);

    return new BlockTransactionSelector(
        miningConfiguration,
        protocolSpec.getTransactionProcessor(),
        blockchain,
        worldState,
        transactionPool,
        blockHeader,
        protocolSpec.getTransactionReceiptFactory(),
        Address.fromHexString(String.format("%020x", 1)),
        Wei.ZERO,
        protocolSpec,
        miningConfiguration
            .getTransactionSelectionService()
            .createPluginTransactionSelector(blockHeader, selectorsStateManager),
        ethScheduler,
        selectorsStateManager,
        Optional.empty(),
        Optional.of(ratemContext));
  }

  private static PendingTransaction pending(final Transaction tx) {
    return PendingTransaction.newPendingTransaction(tx, false, false, (byte) 0, NOW);
  }

  private Transaction writer(final int slots) {
    return transaction(WRITER, Bytes32.leftPad(Bytes.ofUnsignedInt(slots)), WRITER_GAS_LIMIT);
  }

  // every tx has its own funded sender, so there are no nonce dependencies between them
  private Transaction transaction(final Address to, final Bytes payload, final long gasLimit) {
    final var signatureAlgorithm = SignatureAlgorithmFactory.getInstance();
    final var privateKey = signatureAlgorithm.createPrivateKey(BigInteger.valueOf(nextKeySeed++));
    final var keyPair = new KeyPair(privateKey, signatureAlgorithm.createPublicKey(privateKey));
    final Address sender =
        Address.extract(
            Bytes32.wrap(Hash.hash(keyPair.getPublicKey().getEncodedBytes()).getBytes()));
    final var updater = worldState.updater();
    updater.createAccount(sender, 0, Wei.fromEth(10));
    updater.commit();
    return Transaction.builder()
        .gasLimit(gasLimit)
        .gasPrice(Wei.of(10))
        .nonce(0)
        .payload(payload)
        .to(to)
        .value(Wei.ZERO)
        .sender(sender)
        .chainId(CHAIN_ID)
        .guessType()
        .signAndBuild(keyPair);
  }
}
